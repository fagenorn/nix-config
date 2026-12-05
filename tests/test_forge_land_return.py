"""forge-claim land (ADR-claims-013): a landing that frees the lock to sync keeps its place in the queue."""
from unittest import mock

from agent_tools.claims import forge_land_lock as land_lock

from . import test_forge_land_lock as base
from .test_forge_land_lock import A, B, BRANCH, D, EPOCH, REF, SLUG, land, run

TIER = "fast"

RETURN = "refs/agent-locks/land-return/main/"


class ReturnPlaceTest(base.QueueTest):
    """The waiter under test is pull request 11 at A, which held the lock, freed it with its place
    kept and asks again; pull request 12 holds the lock at B and 13 waits at D. It reuses the
    queue test's helpers and masks the queue's own cases, which test_forge_land_lock runs."""

    for _inherited in [name for name in dir(base.QueueTest) if name.startswith("test_")]:
        vars()[_inherited] = None
    del _inherited

    def returned(self):
        return {ref[len(RETURN):]: sha for ref, sha in self.world.refs().items() if ref.startswith(RETURN)}

    def beating(self, since, beat_until=None):
        """A hook step for the return registration of 11: its beater rewrites the beat every step, up
        to `beat_until` seconds (forever when None)."""
        def step(elapsed):
            if beat_until is not None and elapsed > beat_until:
                return
            for ref in [r for r in self.world.refs() if r.startswith(RETURN + str(EPOCH)[0]) and "-11-" in r]:
                self.world.set_ref(ref, None)
            self.world.set_ref(f"{RETURN}{EPOCH + since}-11-{EPOCH + self.now + int(elapsed)}", A)
        return step

    def free_it(self, holding=True):
        """11 holds the lock at A and frees it with its place kept, at 100 seconds of the forge's clock."""
        if holding:
            self.world.set_ref(REF, A)
        self.forge_time(100)
        self.now = 100
        with mock.patch.object(land_lock, "spawn_keeper", return_value=4343) as spawn:
            code, out = run(*land("release", A, "--keep-place", "--since", str(EPOCH)))
        return code, out, spawn

    def test_a_release_whose_freed_lock_another_caller_took_before_the_read_back_still_starts_the_beater(self):
        self.world.set_ref(REF, A)
        self.forge_time(100)
        self.now = 100
        swapped = land_lock.fm.cas_ref

        def freed_then_taken(*args, **kwargs):
            failure = swapped(*args, **kwargs)
            self.world.set_ref(REF, B)  # 12 creates the free lock between the delete and the read-back
            return failure

        with mock.patch.object(land_lock.fm, "cas_ref", freed_then_taken), \
                mock.patch.object(land_lock, "spawn_keeper", return_value=4343) as spawn:
            code, out = run(*land("release", A, "--keep-place", "--since", str(EPOCH)))

        self.assertEqual((code, out["verdict"], out["place"], out["pid"]), (0, "released", {"since": EPOCH, "pr": 11}, 4343))
        self.assertEqual(spawn.call_count, 1)  # without a keeper the registration lapses and a later waiter jumps ahead
        self.assertEqual(self.world.refs().get(REF), B)
        self.assertEqual(self.returned(), {f"{EPOCH}-11-{EPOCH + 100}": A, f"freed-11-{EPOCH + 100}": A})

    def test_a_release_retried_after_its_read_back_was_lost_still_starts_the_beater_once(self):
        self.world.set_ref(REF, A)
        self.forge_time(100)
        self.now = 100
        swapped, read = land_lock.fm.cas_ref, land_lock.fm.read_ref
        state = {"deleted": False, "lost": False}

        def cas(*args, **kwargs):
            failure = swapped(*args, **kwargs)
            state["deleted"] = True
            return failure

        def lost_once(*args, **kwargs):
            value = read(*args, **kwargs)
            if state["deleted"] and not state["lost"]:
                state["lost"] = True
                raise land_lock.fm.ForgeError("gh_failed", "network is unreachable", transient=True)
            return value

        with mock.patch.object(land_lock.fm, "cas_ref", cas), mock.patch.object(land_lock.fm, "read_ref", lost_once), \
                mock.patch.object(land_lock, "spawn_keeper", return_value=4343) as spawn:
            code, out = run(*land("release", A, "--keep-place", "--since", str(EPOCH)))

        self.assertEqual((code, out["verdict"], out["place"], out["pid"]), (0, "released", {"since": EPOCH, "pr": 11}, 4343))
        self.assertEqual((spawn.call_count, self.slept), (1, [20]))  # the retry found the registration it had written
        self.assertEqual(self.returned(), {f"{EPOCH}-11-{EPOCH + 100}": A, f"freed-11-{EPOCH + 100}": A})

    def test_a_landing_that_freed_the_lock_to_sync_asks_again_first_and_holds_off_a_later_waiter_only_within_its_bound(self):
        code, out, spawn = self.free_it()
        self.assertEqual((code, out["verdict"], out["place"]), (0, "released", {"since": EPOCH, "pr": 11}))
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(self.world.refs().get(REF), None)
        self.assertEqual(self.returned(), {f"{EPOCH}-11-{EPOCH + 100}": A, f"freed-11-{EPOCH + 100}": A})

        # 12 takes the lock while 13 registers behind the return; 11 asks again and is first, ahead of 13.
        self.world.set_ref(REF, B)
        self.register(13, 10, 100)
        clock = self.clock(lambda e: (self.beating(0)(e), self.world.set_ref(REF, None) if e == 140 else None),
                           offset=100, alive=10)
        code, out = self.wait(clock)
        self.assertEqual((code, out["verdict"], out["since"], out["position"], out["ahead"]),
                         (0, "acquired", EPOCH, 1, []))
        self.assertEqual(self.world.refs()[REF], A)
        self.assertEqual(self.returned(), {})  # taking the lock again deletes the return registration

        # 13 waits for a free lock while the return registration beats: it does not create it, and
        # takes it once the beat lapses.
        self.lock(None)
        self.pulls(A, base.pull(11, sha=A))
        self.pulls(D, base.pull(13, sha=D))
        self.free_it()
        clock = self.clock(self.beating(0, beat_until=300), offset=100)
        code, out = self.wait(clock, sha=D)
        self.assertEqual((code, out["verdict"], out["took_over"]), (0, "acquired", None))
        self.assertEqual(self.returned(), {})  # the lapsed registration was deleted by the waiter that read it
        # The beater's last beat is at 240 s (its steps are the polls'), so the lapse is read at 421 s.
        self.assertGreaterEqual(out["waited_s"], 240 + land_lock.LEASE_LAPSE)
        self.assertLess(out["waited_s"], 240 + land_lock.LEASE_LAPSE + land_lock.POLL)
        self.assertEqual(len(self.attempts()), 2)  # 11's own create, and now 13's alone
        self.assertEqual(self.world.refs()[REF], D)

        # A return registration that beats past HOLD_BOUND of its free holds off nobody after that.
        self.lock(None)
        self.pulls(A, base.pull(11, sha=A))
        self.pulls(D, base.pull(13, sha=D))
        self.free_it()
        clock = self.clock(self.beating(0), offset=100)
        code, out = self.wait(clock, sha=D)
        self.assertEqual((code, out["verdict"]), (0, "acquired"))
        self.assertEqual(self.returned(), {})
        self.assertGreaterEqual(out["waited_s"], land_lock.HOLD_BOUND)
        self.assertLess(out["waited_s"], land_lock.HOLD_BOUND + land_lock.POLL + 1)
        self.assertEqual(len(self.attempts()), 3)

    def test_a_waiter_registered_in_the_same_second_as_the_returning_places_since_is_behind_it_whatever_the_numbers(self):
        self.free_it()
        self.register(9, 0, 100)  # pull request 9 registers at the forge's second 0, the `since` of 11's place, later than it

        clock = self.clock(self.beating(0), offset=100)
        code, out = self.wait(clock)

        self.assertEqual((code, out["verdict"], out["since"], out["position"], out["ahead"]), (0, "acquired", EPOCH, 1, []))
        self.assertEqual(self.world.refs()[REF], A)

    def test_a_release_run_by_a_step_gives_its_keeper_the_session_above_the_step_not_the_step(self):
        # the release child's parent (300) is the short-lived `landing`; its parent (100) is the session
        chain = {300: (200, "T", "python3"), 200: (100, "T", "bash"), 100: (50, "T", "claude")}
        self.world.set_ref(REF, A)
        self.forge_time(100)
        self.now = 100
        owners = {}
        for flags in ((), ("--from-step",)):
            self.world.set_ref(REF, A)
            for ref in [r for r in self.world.refs() if r.startswith(RETURN)]:
                self.world.set_ref(ref, None)
            with mock.patch.object(land_lock, "spawn_keeper", return_value=4343) as spawn, \
                    mock.patch.object(land_lock.os, "getppid", return_value=300), \
                    mock.patch.object(land_lock, "_proc", side_effect=chain.get):
                code, out = run(*land("release", A, "--keep-place", "--since", str(EPOCH), *flags))
            self.assertEqual((code, out["verdict"]), (0, "released"))
            owners[flags] = spawn.call_args.args[4]
        self.assertEqual(owners, {(): (300, "T"), ("--from-step",): (100, "T")})

    def test_a_second_keep_place_release_of_the_same_pull_request_changes_nothing(self):
        self.free_it()
        refs = self.world.refs()
        code, out, spawn = self.free_it(holding=False)
        self.assertEqual((code, out["verdict"], out["place"]), (0, "released", {"since": EPOCH, "pr": 11}))
        self.assertEqual((spawn.call_count, self.world.refs()), (0, refs))

    def test_the_keeper_beats_the_registration_every_minute_and_ends_when_it_is_gone(self):
        self.world.set_ref(f"{RETURN}freed-11-{EPOCH}", A)
        self.world.set_ref(f"{RETURN}{EPOCH}-11-{EPOCH}", A)
        beats = []

        def hook(elapsed):
            beats.append(sorted(r[len(RETURN):] for r in self.world.refs() if r.startswith(RETURN + str(EPOCH)[0])))
            if elapsed >= 120:
                self.world.set_ref(self.world_return(), None)  # the returning wait took the lock
        clock = self.clock(hook)
        with mock.patch.object(land_lock, "monotonic", clock.monotonic), mock.patch.object(land_lock, "sleep", clock.sleep):
            code, out = run(*land("keep", A, "--pr", "11", "--since", str(EPOCH), "--seconds", "600"))
        self.assertEqual((code, out["verdict"], clock.slept), (0, "ended", [60, 60]))
        self.assertEqual(beats, [[f"{EPOCH}-11-{EPOCH}"], [f"{EPOCH}-11-{EPOCH + 60}"]])  # as each sleep ends

    def forget_args(self):
        return ["land", "forget", "--repo", SLUG, "--branch", BRANCH, "--pr", "11"]

    def test_a_forget_that_runs_between_a_keepers_read_and_its_write_leaves_no_registration(self):
        self.world.set_ref(f"{RETURN}freed-11-{EPOCH}", A)
        self.world.set_ref(f"{RETURN}{EPOCH}-11-{EPOCH}", A)
        real, forgot, written = land_lock.write_lease, [], []

        def forgotten_first(*args, **kwargs):
            if not forgot:
                forgot.append(run(*self.forget_args()))  # the landing's forget lands after the keeper's read
            wrote = real(*args, **kwargs)
            written.append(self.returned())
            return wrote

        clock = self.clock(lambda elapsed: None, offset=60)  # the keeper's beat is a new name, not the seeded one
        with mock.patch.object(land_lock, "write_lease", forgotten_first), \
                mock.patch.object(land_lock, "monotonic", clock.monotonic), mock.patch.object(land_lock, "sleep", clock.sleep):
            code, out = run(*land("keep", A, "--pr", "11", "--since", str(EPOCH), "--seconds", "600"))
        self.assertEqual((forgot[0][0], forgot[0][1]["verdict"]), (0, "forgotten"))
        self.assertEqual((code, out["verdict"]), (0, "ended"))
        self.assertEqual(written, [{f"{EPOCH}-11-{EPOCH + 60}": A}])  # the keeper wrote a beat after the forget...
        self.assertEqual(self.returned(), {})  # ...and took it back

    def test_a_keeper_that_cannot_take_back_its_late_beat_reports_the_ref_that_survives(self):
        self.world.set_ref(f"{RETURN}freed-11-{EPOCH}", A)
        self.world.set_ref(f"{RETURN}{EPOCH}-11-{EPOCH}", A)
        real, swapped, forgot = land_lock.write_lease, land_lock.fm.cas_ref, []

        def forgotten_first(*args, **kwargs):
            if not forgot:
                forgot.append(run(*self.forget_args()))
            return real(*args, **kwargs)

        def refused_after_the_forget(*args, **kwargs):
            if forgot:
                raise land_lock.fm.ForgeError("gh_failed", "forge refused the delete", transient=True)
            return swapped(*args, **kwargs)

        clock = self.clock(lambda elapsed: None, offset=60)
        with mock.patch.object(land_lock, "write_lease", forgotten_first), \
                mock.patch.object(land_lock.fm, "cas_ref", refused_after_the_forget), \
                mock.patch.object(land_lock, "monotonic", clock.monotonic), mock.patch.object(land_lock, "sleep", clock.sleep):
            code, out = run(*land("keep", A, "--pr", "11", "--since", str(EPOCH), "--seconds", "600"))
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "gh_failed"))
        self.assertIn(f"{EPOCH}-11-{EPOCH + 60}", out["detail"])
        self.assertEqual(self.returned(), {f"{EPOCH}-11-{EPOCH + 60}": A})

    def test_a_forget_removes_the_registration_a_keeper_rewrote_after_the_free_time_went(self):
        self.world.set_ref(f"{RETURN}freed-11-{EPOCH}", A)
        self.world.set_ref(f"{RETURN}{EPOCH}-11-{EPOCH}", A)
        self.forge_time(100)
        swapped, kept = land_lock.fm.cas_ref, []

        def keeper_beats_after_the_free_time(slug, node, ref, old, new):
            failure = swapped(slug, node, ref, old, new)
            if ref.endswith(f"freed-11-{EPOCH}") and not kept:
                kept.append(land_lock.write_lease(  # a keeper that read the free time before it was deleted
                    SLUG, BRANCH, lambda: node, 11, A, EPOCH,
                    [w for w in land_lock.read_returns(SLUG, BRANCH)[0]], EPOCH + 60, prefix=RETURN))
            return failure

        with mock.patch.object(land_lock.fm, "cas_ref", keeper_beats_after_the_free_time):
            code, out = run(*self.forget_args())
        self.assertEqual((code, out["verdict"], len(kept)), (0, "forgotten", 1))
        self.assertEqual(self.returned(), {})

    def world_return(self):
        return next(r for r in self.world.refs() if r.startswith(RETURN + str(EPOCH)[0]))
