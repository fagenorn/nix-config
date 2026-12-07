---
area: Verification
budget: 200 lines
---

# Verification

Verification is what happens after a merge for an issue whose evidence only the world can give. A held issue carries a machine-readable check that scheduled runs on each host evaluate and, when it passes, close.

## Language

**Check**:
One named test a verify block asks a host to settle for a held issue. A check runs a contract command, a committed script or a built-in probe, or puts a question or action for the owner. The runner runs one unattended only when it is evidence with no effects and any command it names is a declared verification command; every other check waits for the owner, a declared command outside that list and an evidence check whose command is prose included: once its trigger fires, the owner is asked once to perform it by hand, and an accept records `pass` with nothing run (ADR-verification-011). A run a signal ended is neither a pass nor a fail: the runner starts it once more after a back-off and then holds the check until the next pass, with a longer back-off each pass it stays interrupted.
_Avoid_: assertion

**Could not run**:
The ending of a run that never judged its check: the tool is missing, the login was refused (401), a rate limit hit (429) or the trigger has not fired. The runner records it, labels nothing, files nothing and runs the check again on the next pass (a check the owner approved runs again under that approval); only a run that judged the check can fail it. A run that judged an assert check failed counts toward its failure only with two later passes: it counts as failed when three passes agree, a pass in between settles it, and a could-not-run pass neither counts nor clears. A refused login or a rate limit is read only from a transport diagnostic (`gh: ... (HTTP 401)`, `curl: (22) ... error: 429`, an `HTTP/2 429` status line), a built-in probe's included, never from the words of an assertion.
_Avoid_: soft fail

**Run count check**:
A check declared over the next N runs of a workflow. The runner counts the runs after the hold (or after a Run it again answer), waits until N have finished, then hands them to the check's verification command or committed script, which judges them; no sprint needs to be alive, and its wait is bounded by its expiry, not by a waiver.
_Avoid_: sprint proof

**Failure card**:
The one inbox card a held issue gets when a check counts as failed or runs out of time: it shows each such check's output or numbers and offers file a fix, run it again, or accept as it is with a reason. Nothing closes not verified in silence. For a check whose period is already over (its script says `# verify-period: fixed`), the card offers only file a fix and accept, and says why in one line.
_Avoid_: decision prompt

**Period anchor**:
The moment a period check measures from. Run it again sets it to the time of the answer, so the check measures a period that starts then, and its expiry window waits until that period is over. A hold can name the activation of a merge as the start of memory-floor week (`--activated`). A check reads the answer's time from VERIFY_PENDING_ANCHOR, which beats an anchor the hold names.
_Avoid_: since date

**Held issue**:
An issue kept open after its change merged because an evidence criterion is still unproven. It holds a verify block in its hold comment.
_Avoid_: pending issue

**Owner prompt**:
A comment asking the owner to approve, act on or decide a check, or to say what to happen to a failed or expired one (the **Failure card**). Each prompt is an owner-action marker with tick boxes, posted once per identity. One approval of a live or paid command covers its reruns until the check or its command changes. A check bound to one host that has not reported for seven days runs out of time and gets the failure card, not a prompt.

**Probe**:
A read-only observation a check makes of the live system, such as a forge setting or a log window. A probe never changes state.

**Retired host**:
A host that will not run passes again, mapped in the runner to the successor that takes the checks the unattended gate would run; a check no host can take is reported `host_retired`.
_Avoid_: dead host

**Verification pass**:
One scheduled run of the verify-pending runner on a host. It reads the due checks of every held issue in the fleet registry, runs the runnable ones and closes the issues whose checks pass.
_Avoid_: verify run

**Verified tree**:
A tree whose verification result the project records against the exact tree object, so that an unchanged tree needs no second verification. It is addressed by tree, not by commit.
_Avoid_: verified commit

**Verify block**:
The one fenced block with the info string `verify` in a hold comment: a strict, machine-readable list of the checks that decide the held issue. Only a comment by an owner or member carries a block the runner trusts.
_Avoid_: check block
