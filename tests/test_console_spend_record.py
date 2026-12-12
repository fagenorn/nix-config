"""The spend record (#2619): the SQLite store under the spend reader."""

import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from agent_tools.console import spend_record
from agent_tools.console.spend import Key, Tokens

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


if __name__ == "__main__":
    unittest.main()
