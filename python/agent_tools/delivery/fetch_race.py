"""How a failed `git fetch origin` is read: a failure of the network, or a lost race for a tracking ref.

`issue_branch.fetch_origin` and `fail_proof` run the fetch once more after `FETCH_RETRY_PAUSE` seconds when its stderr is
either of these; `stacked_branch` does so for a lost race only.
"""

FETCH_RETRY_PAUSE = 2
NETWORK_FAILURES = ("network is unreachable", "connection timed out", "connection reset",
                    "could not resolve host", "early eof", "remote end hung up")
RACE_FAILURES = ("incorrect old value", "but expected")  # another fetch moved the tracking ref first


def network_failure(detail: object) -> bool:
    """True when git's stderr names a failure of the network rather than of the repository."""
    return isinstance(detail, str) and any(marker in detail.lower() for marker in NETWORK_FAILURES)


def lost_race(detail: object) -> bool:
    """True when git's stderr says another fetch of the same repository moved the tracking ref first, in either of
    its two wordings (`incorrect old value provided`, `cannot lock ref '...': is at <oid> but expected <oid>`)."""
    return isinstance(detail, str) and any(marker in detail for marker in RACE_FAILURES)
