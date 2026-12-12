"""The spend record (#2619): the SQLite store under the spend reader."""

import contextlib
import io
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import spend, spend_record
from agent_tools.console.spend import SESSION, Key, Tokens
from agent_tools.hosts import model_pricing
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"

STAMP = "prices-a"
DAY = "2026-12-01"
KEY = Key(DAY, "s1", ("s1", "r1"), "a1", "AGENT")
OTHER_KEY = Key("2026-12-02", None, None, None, "PING")


def part(message, file_id, seq, day=DAY, key=KEY, usage=(1, 2, 3, 4, 0, 2)):
    return spend_record.Part(message, file_id, seq, day, key, "claude-opus-4-5", usage)


class RecordStoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "spend-record.sqlite3"

    def fill(self, record):
        first = record.put_file("/t/a.jsonl", 11, 100, 5_000, 90)
        second = record.put_file("/t/b.jsonl", 12, 200, 6_000, 200)
        record.upsert_parts([part("m1", first, 1), part("m1", second, 2, usage=(9, 9, 9, 9, 1, 8)),
                             part("m2", second, 3, "2026-12-02", OTHER_KEY)])
        record.save_totals({KEY: Tokens(10, 11, 12, 13, 0.5, False),
                            OTHER_KEY: Tokens(1, 0, 0, 2, 0.25, True)})
        record.commit()
        return first, second

    def test_a_reopened_record_returns_its_rows_and_another_stamp_opens_it_empty(self):
        record = spend_record.SpendRecord(self.path, STAMP)
        self.assertIs(record.fresh, True)
        first, second = self.fill(record)
        record.close()

        reopened = spend_record.SpendRecord(self.path, STAMP)
        self.assertIs(reopened.fresh, False)
        self.assertEqual(reopened.files(), {
            "/t/a.jsonl": spend_record.FileRow(first, "/t/a.jsonl", 11, 100, 5_000, 90),
            "/t/b.jsonl": spend_record.FileRow(second, "/t/b.jsonl", 12, 200, 6_000, 200)})
        found = reopened.lookup_parts(["m1", "m2", "absent"])
        self.assertEqual(sorted(found), ["m1", "m2"])
        self.assertEqual(sorted(found["m1"]), [part("m1", first, 1),
                                               part("m1", second, 2, usage=(9, 9, 9, 9, 1, 8))])
        self.assertEqual(found["m2"], [part("m2", second, 3, "2026-12-02", OTHER_KEY)])
        self.assertEqual(reopened.load_totals(), {KEY: Tokens(10, 11, 12, 13, 0.5, False),
                                                  OTHER_KEY: Tokens(1, 0, 0, 2, 0.25, True)})
        reopened.close()

        other = spend_record.SpendRecord(self.path, "prices-b")
        self.assertIs(other.fresh, True)
        self.assertEqual((other.files(), other.lookup_parts(["m1"]), other.load_totals()),
                         ({}, {}, {}))
        other.close()

    def test_a_record_of_another_version_or_damaged_bytes_is_replaced_by_an_empty_one(self):
        record = spend_record.SpendRecord(self.path, STAMP)
        self.fill(record)
        record.close()
        raw = sqlite3.connect(self.path)
        raw.execute("PRAGMA user_version = 999")
        raw.commit()
        raw.close()
        replaced = spend_record.SpendRecord(self.path, STAMP)
        self.assertIs(replaced.fresh, True)
        self.assertEqual(replaced.files(), {})
        replaced.close()

        self.path.write_bytes(b"not a database " * 400)
        Path(f"{self.path}-wal").write_bytes(b"stale")
        damaged = spend_record.SpendRecord(self.path, STAMP)
        self.assertIs(damaged.fresh, True)
        self.assertEqual(damaged.files(), {})
        self.assertFalse(Path(f"{self.path}-wal").exists() and
                         Path(f"{self.path}-wal").read_bytes() == b"stale")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        damaged.close()

    def test_a_record_another_process_holds_locked_is_kept_not_taken_for_damage(self):
        record = spend_record.SpendRecord(self.path, STAMP)
        self.fill(record)
        record.close()
        holder = sqlite3.connect(self.path, isolation_level=None)
        holder.execute("PRAGMA journal_mode = DELETE")  # a WAL writer leaves readers free
        holder.execute("BEGIN EXCLUSIVE")
        self.addCleanup(holder.close)
        with self.assertRaises(sqlite3.OperationalError):
            spend_record.SpendRecord(self.path, STAMP, busy_ms=50)
        holder.execute("ROLLBACK")
        holder.close()
        again = spend_record.SpendRecord(self.path, STAMP)
        self.assertIs(again.fresh, False)
        again.close()

    def test_lookup_deletion_by_file_and_pruning_by_day(self):
        record = spend_record.SpendRecord(None, STAMP)
        self.assertIs(record.fresh, True)
        file_id = record.put_file("/t/a.jsonl", 1, 10, 20, 10)
        old = [part(f"old{n}", file_id, n) for n in range(1200)]
        record.upsert_parts(old + [part("new", file_id, 1200, "2026-12-05", OTHER_KEY)])
        self.assertEqual(len(record.lookup_parts([f"old{n}" for n in range(1200)] + ["new"])), 1201)
        record.upsert_parts([part("new", file_id, 1200, "2026-12-05", OTHER_KEY, (7, 7, 7, 7, 0, 7))])
        self.assertEqual(record.lookup_parts(["new"])["new"][0].usage, (7, 7, 7, 7, 0, 7))
        record.save_totals({KEY: Tokens(1, 1, 1, 1, 1.0, False),
                            OTHER_KEY: Tokens(2, 2, 2, 2, 2.0, False)})

        record.prune("2026-12-02")
        self.assertEqual(sorted(record.lookup_parts(["old5", "new"])), ["new"])
        self.assertEqual(record.load_totals(), {OTHER_KEY: Tokens(2, 2, 2, 2, 2.0, False)})

        self.assertEqual(record.delete_file("/t/a.jsonl"), ["new"])
        self.assertEqual((record.files(), record.lookup_parts(["new"])), ({}, {}))
        record.close()


def assistant(mid, sid, input, day=DAY):
    line = {"type": "assistant", "sessionId": sid, "timestamp": f"{day}T10:00:00.000Z",
            "message": {"id": mid, "model": "claude-sonnet-4-6", "usage": {"input_tokens": input}}}
    return (json.dumps(line) + "\n").encode()


def priced_input(count):
    return spend.priced("claude-sonnet-4-6", {"input_tokens": count})


class RecordReaderTest(unittest.TestCase):
    FILES, IDS = 4, 50

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        slug = self.tmp / "projects" / "-srv-p00"
        slug.mkdir(parents=True)
        # File k holds 49 ids of its own (input n each) and the id SHARED, whose usage grows with k.
        for k in range(1, self.FILES + 1):
            lines = [assistant(f"M{k}-{n}", f"s{k}", n) for n in range(1, self.IDS)]
            (slug / f"s{k}.jsonl").write_bytes(b"".join(lines + [assistant("SHARED", f"s{k}", 10 * k)]))

    def expected(self):
        """Each id once, from the data; SHARED under the first file's key at its largest usage."""
        totals = {Key(DAY, f"s{k}", None, None, SESSION):
                  sum((priced_input(n) for n in range(1, self.IDS)), Tokens())
                  for k in range(1, self.FILES + 1)}
        first = Key(DAY, "s1", None, None, SESSION)
        totals[first] += priced_input(10 * self.FILES)
        return totals

    def assert_totals(self, totals):
        expected = self.expected()
        self.assertEqual(set(totals), set(expected))
        for key, tokens in expected.items():
            self.assertEqual(totals[key].input, tokens.input)
            self.assertAlmostEqual(totals[key].dollars, tokens.dollars)

    def test_after_a_read_the_reader_holds_at_most_one_files_message_ids(self):
        record = self.tmp / "spend-record.sqlite3"
        reader = spend.SpendReader(record=record)
        self.addCleanup(reader.close)
        reader.read([self.tmp / "projects"], DAY)
        self.assertGreater(reader.held_message_ids(), 0)
        self.assertLessEqual(reader.held_message_ids(), self.IDS)
        self.assert_totals(reader.snapshot().totals)

        again = spend.SpendReader(record=record)
        self.addCleanup(again.close)
        again.read([self.tmp / "projects"], DAY)
        self.assertLessEqual(again.held_message_ids(), self.IDS)
        self.assert_totals(again.snapshot().totals)

    def test_an_id_older_than_the_window_leaves_the_record(self):
        later, window = "2026-12-03", "2026-12-02"
        slug = self.tmp / "p2" / "-srv-p00"
        slug.mkdir(parents=True)
        # OLD is dated D; NEW is inside the window; STRADDLE is dated D in one file, inside it in another.
        (slug / "s1.jsonl").write_bytes(assistant("OLD", "s1", 5))
        (slug / "s2.jsonl").write_bytes(assistant("NEW", "s2", 7, later))
        (slug / "s3.jsonl").write_bytes(assistant("STRADDLE", "s3", 11))
        (slug / "s4.jsonl").write_bytes(assistant("STRADDLE", "s4", 20, later))
        record = self.tmp / "spend-record.sqlite3"
        reader = spend.SpendReader(record=record)
        self.addCleanup(reader.close)
        reader.read([self.tmp / "p2"], DAY)
        self.assertEqual(self.stored_days(record), {DAY: 2, later: 2})

        reader.read([self.tmp / "p2"], window)
        self.assertEqual(self.stored_days(record), {later: 2})
        cold = spend.SpendReader()
        cold.read([self.tmp / "p2"], window)
        self.assertEqual(set(cold.snapshot().totals),
                         {Key(later, "s2", None, None, SESSION), Key(later, "s4", None, None, SESSION)})
        warm = reader.snapshot().totals
        self.assertEqual(set(warm), set(cold.snapshot().totals))
        for key, tokens in cold.snapshot().totals.items():
            self.assertEqual(warm[key].input, tokens.input)
            self.assertAlmostEqual(warm[key].dollars, tokens.dollars)

    @staticmethod
    def stored_days(record):
        db = sqlite3.connect(record)
        try:
            return dict(db.execute("SELECT day, COUNT(*) FROM parts GROUP BY day"))
        finally:
            db.close()


class CountingOpener:
    """An opener that records each file it opens and the bytes read from it."""

    def __init__(self):
        self.opened, self.bytes = [], 0

    def __call__(self, path):
        self.opened.append(Path(path))
        return _CountingFile(self, open(path, "rb"))


class _CountingFile:
    def __init__(self, owner, handle):
        self._owner, self._handle = owner, handle

    def seek(self, *args):
        return self._handle.seek(*args)

    def read(self, count=-1):
        data = self._handle.read(count)
        self._owner.bytes += len(data)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._handle.close()


class RecordResumeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.projects = self.tmp / "projects"
        slug = self.projects / "-srv-p00"
        run = slug / "s1" / "subagents" / "workflows" / "r1"
        run.mkdir(parents=True)
        self.files = [slug / f"s{k}.jsonl" for k in range(1, 5)]
        for k, path in enumerate(self.files, 1):
            path.write_bytes(assistant(f"M{k}", f"s{k}", k) + assistant("SHARED", f"s{k}", 10 * k))
        self.journal = run / "journal.jsonl"
        self.journal.write_bytes(json.dumps(
            {"type": "started", "agentId": "a1", "label": "work", "phase": "implement"}).encode() + b"\n")
        self.record = self.tmp / "spend-record.sqlite3"

    def start(self, opener=None, *, record=None, projects=None, ping_log=None, repo_of=None):
        options = {"repo_of": repo_of} if repo_of else {}
        reader = spend.SpendReader(opener=opener, record=record or self.record, **options)
        self.addCleanup(reader.close)
        reader.read(projects or [self.projects], DAY, ping_log)
        return reader

    def test_a_second_start_opens_no_unchanged_file_and_reads_only_new_bytes(self):
        self.start().close()
        appended = assistant("NEW", "s2", 77)
        with open(self.files[1], "ab") as handle:
            handle.write(appended)

        opener = CountingOpener()
        resumed = self.start(opener)
        self.assertEqual(opener.opened, [self.files[1]])
        self.assertEqual(opener.bytes, len(appended))

        cold = spend.SpendReader()
        cold.read([self.projects], DAY)
        warm, expected = resumed.snapshot().totals, cold.snapshot().totals
        self.assertEqual(set(warm), set(expected))
        for key, tokens in expected.items():
            self.assertEqual(warm[key].input, tokens.input)
            self.assertAlmostEqual(warm[key].dollars, tokens.dollars)

        self.files[2].unlink()
        again = self.start(opener)
        self.assertEqual(opener.opened, [self.files[1]])
        self.assertNotIn(str(self.files[2]), again._record.files())
        self.assertIn(str(self.files[0]), again._record.files())

    @staticmethod
    def day_totals(snapshot):
        days = {}
        for key, tokens in snapshot.totals.items():
            days[key.day] = days.get(key.day, Tokens()) + tokens
        return days

    def assert_equal_totals(self, warm, expected):
        self.assertEqual(set(warm), set(expected))
        for key, tokens in expected.items():
            self.assertEqual(warm[key].input, tokens.input)
            self.assertAlmostEqual(warm[key].dollars, tokens.dollars)

    def assert_equal_snapshots(self, warm, cold):
        self.assert_equal_totals(warm.totals, cold.totals)
        for member in ("journals", "programs", "names", "repos", "engine", "starters"):
            self.assertEqual(getattr(warm, member), getattr(cold, member), member)

    def test_totals_with_the_record_equal_a_cold_read_in_any_file_order(self):
        # Names, a journal with a child phase, a ping log, and SHARED in a second projects folder.
        def named(sid, name, tag="agent-name", field="agentName"):
            return (json.dumps({"type": tag, field: name, "sessionId": sid, "cwd": f"/srv/{sid}"})
                    + "\n").encode()

        with open(self.files[0], "ab") as handle:
            handle.write(named("s1", "first"))
        with open(self.files[1], "ab") as handle:
            handle.write(named("s2", "beta", "custom-title", "customTitle"))
        with open(self.journal, "ab") as handle:
            for agent, label, phase in (("a2", "child", "\u25b8 sub"), ("a3", "land it", "Land")):
                handle.write(json.dumps({"type": "started", "agentId": agent, "label": label,
                                         "phase": phase}).encode() + b"\n")
        ping_log = self.tmp / "pings.jsonl"
        ping = {"event": "ping", "ts": f"{DAY}T11:00:00.000Z", "conversation": "c1",
                "model": "claude-sonnet-4-6", "usage": {"input_tokens": 3}}
        ping_log.write_bytes((json.dumps(ping) + "\n" + json.dumps(ping) + "\n").encode())
        other = self.tmp / "other" / "-srv-p01"
        other.mkdir(parents=True)
        (other / "t1.jsonl").write_bytes(assistant("SHARED", "t1", 25) + assistant("T1", "t1", 6))
        roots = [self.projects, self.tmp / "other"]

        cold = spend.SpendReader()
        cold.read(roots, DAY, ping_log)
        self.assertEqual(cold.snapshot().names, {"s1": "first", "s2": "beta"})
        self.assertEqual(cold.snapshot().programs, {("s1", "r1"): spend.BATCH})

        self.start(ping_log=ping_log, projects=roots).close()
        renamed = named("s1", "renamed")
        with open(self.files[1], "ab") as handle:
            handle.write(renamed)
        opener, asked = CountingOpener(), []
        resumed = self.start(opener, ping_log=ping_log, projects=roots,
                             repo_of=lambda cwd: asked.append(cwd) or cwd)
        self.assertEqual(opener.opened, [self.files[1]])
        self.assertEqual(asked, [])
        again = spend.SpendReader()
        again.read(roots, DAY, ping_log)
        self.assert_equal_snapshots(resumed.snapshot(), again.snapshot())
        self.assertEqual(resumed.snapshot().names, {"s1": "renamed", "s2": "beta"})
        self.assertEqual(resumed.snapshot().journals[("s1", "r1")],
                         {"a1": "work", "a2": "child", "a3": "land it"})
        self.assertEqual(resumed.snapshot().totals[Key(DAY, None, None, None, spend.PING)].input, 3)

        reverse = self.start(record=self.tmp / "reverse.sqlite3", ping_log=ping_log,
                             projects=roots[::-1])
        forward, backward = self.day_totals(again.snapshot()), self.day_totals(reverse.snapshot())
        self.assert_equal_totals(backward, forward)
        expected = priced_input(1) + priced_input(2) + priced_input(3) + priced_input(4) \
            + priced_input(40) + priced_input(6) + priced_input(3)
        self.assertEqual(forward[DAY].input, expected.input)
        reverse.close()
        resumed_reverse = self.start(record=self.tmp / "reverse.sqlite3", ping_log=ping_log,
                                     projects=roots[::-1])
        self.assert_equal_totals(self.day_totals(resumed_reverse.snapshot()), forward)


class RecordTrustTest(unittest.TestCase):
    assert_equal_totals = RecordResumeTest.assert_equal_totals

    DAMAGES = ("corrupt", "truncated", "missing", "new inode", "shrunk", "same size",
               "journal on a new inode", "ping log on a new inode")

    def seed(self, tmp):
        """Three transcripts (one with a name, all with SHARED), a journal and a ping log."""
        slug = tmp / "projects" / "-srv-p00"
        run = slug / "s1" / "subagents" / "workflows" / "r1"
        run.mkdir(parents=True)
        self.files = [slug / f"s{k}.jsonl" for k in range(1, 4)]
        for k, path in enumerate(self.files, 1):
            lines = [assistant(f"M{k}-{n}", f"s{k}", 100 * k + n) for n in (1, 2, 3)]
            name = [json.dumps({"type": "agent-name", "agentName": f"name{k}", "sessionId": f"s{k}",
                                "cwd": f"/srv/s{k}"}).encode() + b"\n"] if k == 2 else []
            path.write_bytes(b"".join(name + lines + [assistant("SHARED", "shared", 9 * k)]))
        self.journal = run / "journal.jsonl"
        self.journal.write_bytes(b"".join(
            json.dumps({"type": "started", "agentId": agent, "label": label, "phase": phase}).encode() + b"\n"
            for agent, label, phase in (("a1", "work", "implement"), ("a2", "kid", "\u25b8 sub"))))
        self.pings = tmp / "pings.jsonl"
        ping = {"event": "ping", "ts": f"{DAY}T11:00:00.000Z", "conversation": "c1",
                "model": "claude-sonnet-4-6", "usage": {"input_tokens": 3}}
        self.pings.write_bytes(json.dumps(ping).encode() + b"\n")
        return tmp / "projects", tmp / "spend-record.sqlite3"

    def replace_new_inode(self, path, content):
        path.with_name("swap").write_bytes(content)
        os.replace(path.with_name("swap"), path)

    def rewrite_same_size(self, path, content):
        before = os.stat(path)
        self.assertEqual(len(content), before.st_size)
        path.write_bytes(content)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))

    def damages(self):
        second = self.files[1]
        kept = assistant("M2-1", "s2", 201) + assistant("M2-9", "s2", 77) + assistant("SHARED", "shared", 18)
        return {
            "corrupt": lambda record: record.write_bytes(b"not a database " * 400),
            "truncated": lambda record: record.write_bytes(record.read_bytes()[:3000]),
            "missing": lambda record: [Path(f"{record}{suffix}").unlink(missing_ok=True)
                                       for suffix in ("", "-wal", "-shm")],
            "new inode": lambda record: self.replace_new_inode(second, kept),
            "shrunk": lambda record: second.write_bytes(assistant("M2-1", "s2", 201)),
            "same size": lambda record: self.rewrite_same_size(
                second, second.read_bytes().replace(b'"input_tokens": 202', b'"input_tokens": 102')),
            "journal on a new inode": lambda record: self.replace_new_inode(
                self.journal, json.dumps({"type": "started", "agentId": "a1", "label": "other",
                                          "phase": "plan"}).encode() + b"\n"),
            "ping log on a new inode": lambda record: self.replace_new_inode(
                self.pings, self.pings.read_bytes().replace(b'"input_tokens": 3', b'"input_tokens": 5')),
        }

    def test_a_damaged_record_or_a_replaced_row_is_read_again_with_cold_totals(self):
        for name in self.DAMAGES:
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                projects, record = self.seed(Path(folder).resolve())
                first = spend.SpendReader(record=record)
                first.read([projects], DAY, self.pings)
                first.close()
                self.damages()[name](record)

                second = spend.SpendReader(record=record)
                self.addCleanup(second.close)
                second.read([projects], DAY, self.pings)
                cold = spend.SpendReader()
                cold.read([projects], DAY, self.pings)
                warm, expected = second.snapshot(), cold.snapshot()
                self.assert_equal_totals(warm.totals, expected.totals)
                # The repository of a session is found once per session ever, so it is not file-tagged.
                for member in ("journals", "programs", "names", "engine", "starters"):
                    self.assertEqual(getattr(warm, member), getattr(expected, member), member)
                if name in ("new inode", "shrunk"):
                    self.assertNotIn("name2", second.snapshot().names.values())

    def test_a_changed_price_table_reprices_every_stored_sum(self):
        with tempfile.TemporaryDirectory() as folder:
            projects, record = self.seed(Path(folder).resolve())
            first = spend.SpendReader(record=record)
            first.read([projects], DAY, self.pings)
            first.close()
            before = model_pricing.table_stamp()
            dearer = model_pricing.Rates(30.0, 150.0, 37.5, 60.0, 3.0)
            with mock.patch.dict(model_pricing._ROWS, {"claude-sonnet-4-6": dearer}):
                self.assertNotEqual(model_pricing.table_stamp(), before)
                opener = CountingOpener()
                second = spend.SpendReader(opener=opener, record=record)
                self.addCleanup(second.close)
                second.read([projects], DAY, self.pings)
                cold = spend.SpendReader()
                cold.read([projects], DAY, self.pings)
                self.assertGreater(len(opener.opened), len(self.files))
                self.assert_equal_totals(second.snapshot().totals, cold.snapshot().totals)
                stale = first.snapshot().totals
                self.assertNotEqual({key: t.dollars for key, t in second.snapshot().totals.items()},
                                    {key: t.dollars for key, t in stale.items()})
            self.assertEqual(model_pricing.table_stamp(), before)

    def test_a_failure_in_a_warm_read_rebuilds_it_and_an_unwritable_record_falls_back_to_memory(self):
        with tempfile.TemporaryDirectory() as folder:
            projects, record = self.seed(Path(folder).resolve())
            first = spend.SpendReader(record=record)
            first.read([projects], DAY, self.pings)
            first.close()
            with open(self.files[0], "ab") as handle:
                handle.write(assistant("NEW", "s1", 5))
            warm = spend.SpendReader(record=record)
            self.addCleanup(warm.close)
            damaged = sqlite3.DatabaseError("database disk image is malformed")
            damaged.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
            with mock.patch.object(spend_record.SpendRecord, "lookup_parts", side_effect=damaged):
                warm.read([projects], DAY, self.pings)
            self.assertIs(warm.rebuilding, True)
            self.assertFalse(record.exists())
            warm.read([projects], DAY, self.pings)
            cold = spend.SpendReader()
            cold.read([projects], DAY, self.pings)
            self.assertIs(warm.rebuilding, False)
            self.assert_equal_totals(warm.snapshot().totals, cold.snapshot().totals)
            self.assertTrue(record.exists())

            blocker = Path(folder) / "blocker"
            blocker.write_bytes(b"")
            unwritable = spend.SpendReader(record=blocker / "spend-record.sqlite3")
            self.addCleanup(unwritable.close)
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                unwritable.read([projects], DAY, self.pings)
                unwritable.read([projects], DAY, self.pings)
            self.assertEqual(stderr.getvalue().count("console: spend_record_unwritable"), 1)
            self.assertIs(unwritable.rebuilding, False)
            self.assert_equal_totals(unwritable.snapshot().totals, cold.snapshot().totals)

    def warm_reader(self, folder):
        """A reader over a seeded record whose first file has grown, so its read looks parts up."""
        projects, record = self.seed(Path(folder).resolve())
        first = spend.SpendReader(record=record)
        first.read([projects], DAY, self.pings)
        first.close()
        with open(self.files[0], "ab") as handle:
            handle.write(assistant("NEW", "s1", 5))
        warm = spend.SpendReader(record=record)
        self.addCleanup(warm.close)
        return warm, projects, record

    def test_a_passing_error_in_a_warm_read_is_raised_and_the_record_kept(self):
        for name, error in (
                ("disk full", sqlite3.OperationalError("database or disk is full")),
                ("cannot open", sqlite3.OperationalError("unable to open database file")),
                ("programming", sqlite3.ProgrammingError("a bug"))):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                warm, projects, record = self.warm_reader(folder)
                error.sqlite_errorcode = {"disk full": sqlite3.SQLITE_FULL,
                                          "cannot open": sqlite3.SQLITE_CANTOPEN}.get(name, 0)
                with mock.patch.object(spend_record.SpendRecord, "lookup_parts", side_effect=error):
                    with self.assertRaises(sqlite3.DatabaseError):
                        warm.read([projects], DAY, self.pings)
                self.assertIs(warm.rebuilding, False)
                self.assertTrue(record.exists())
                self.assertGreater(record.stat().st_size, 0)

    def test_rows_that_disagree_are_damage_that_a_cold_read_repairs(self):
        edits = {
            "a key row that does not decode": "UPDATE keys SET key = 'not json' WHERE key_id = "
                                              "(SELECT MIN(key_id) FROM keys)",
            "a part naming an absent key row": "DELETE FROM keys WHERE key_id = (SELECT MIN(key_id) FROM keys)",
        }
        for name, statement in edits.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                projects, record = self.seed(Path(folder).resolve())
                first = spend.SpendReader(record=record)
                first.read([projects], DAY, self.pings)
                first.close()
                raw = sqlite3.connect(record)
                raw.execute(statement)
                raw.commit()
                raw.close()
                second = spend.SpendReader(record=record)
                self.addCleanup(second.close)
                second.read([projects], DAY, self.pings)
                if second.rebuilding:  # the damage showed after the open, in a load
                    second.read([projects], DAY, self.pings)
                cold = spend.SpendReader()
                cold.read([projects], DAY, self.pings)
                self.assertIs(second.rebuilding, False)
                self.assert_equal_totals(second.snapshot().totals, cold.snapshot().totals)
                third = spend.SpendReader(record=record)
                self.addCleanup(third.close)
                third.read([projects], DAY, self.pings)
                self.assert_equal_totals(third.snapshot().totals, cold.snapshot().totals)

    def test_a_file_that_is_no_longer_listed_takes_its_names_and_labels_with_it(self):
        with tempfile.TemporaryDirectory() as folder:
            projects, record = self.seed(Path(folder).resolve())
            first = spend.SpendReader(record=record)
            first.read([projects], DAY, self.pings)
            first.close()
            self.assertEqual(first.snapshot().names, {"s2": "name2"})
            self.assertIn(("s1", "r1"), first.snapshot().journals)
            self.files[1].unlink()
            self.journal.unlink()

            second = spend.SpendReader(record=record)
            self.addCleanup(second.close)
            second.read([projects], DAY, self.pings)
            cold = spend.SpendReader()
            cold.read([projects], DAY, self.pings)
            self.assertEqual(cold.snapshot().names, {})
            for reader in (second, spend.SpendReader(record=record)):
                self.addCleanup(reader.close)
                reader.read([projects], DAY, self.pings)
                for member in ("names", "journals", "programs"):
                    self.assertEqual(getattr(reader.snapshot(), member),
                                     getattr(cold.snapshot(), member), member)


if __name__ == "__main__":
    unittest.main()
