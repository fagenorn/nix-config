"""forge-claim land (ADR-claims-013): a landing that frees the lock to sync keeps its place in the queue."""
from unittest import mock

from agent_tools.claims import forge_land_lock as land_lock

from . import test_forge_land_lock as base
from .test_forge_land_lock import A, B, D, EPOCH, REF, SLUG, land, run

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

    def world_return(self):
        return next(r for r in self.world.refs() if r.startswith(RETURN + str(EPOCH)[0]))
