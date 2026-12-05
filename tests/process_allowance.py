"""The one allowance of real seconds a test's process wait tolerates under the suite's load (#2288).

`tests/wake_proof_world.py` (`SAFETY`, `HANG_BOUND`), `tests/test_engine_stop.py` (`until`, `gone`),
`tests/test_engine_resume.py` (`wait_until`) and `tests/test_engine_strays.py` read it; none holds a literal of seconds
at a call site. `tests/test_engine_stop.py` also runs alone (`python/agent_tools/delivery/suite_alone.json`), because its
in-process `end_tree` cases read `ps` under the product's 1 s `WALK_SECONDS`, which no allowance can widen.
"""

# Sizing. A wait that comes true ends in under a second on an idle host, so a larger allowance slows only a case that
# fails. 60 s is the bound the wake proof already held for its launcher and fakes, and twice the 30 s the `until` and
# `wait_until` helpers held. It was chosen as that margin over what those waits held, not measured: no whole-suite run
# at 16 jobs (`eleven-m5`'s `suite_jobs`) has recorded the slowest wait. The wake proof's `run` timeout is derived above it.
PROCESS_WAIT_SECONDS = 60
