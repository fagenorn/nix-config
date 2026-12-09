# ADR-console-122 — A manager's repeated send is answered and not stored again

A manager whose send timed out sent it again, and the console stored it again: on 8 Dec one reply was stored four times (#2473). Under `_ingest`, each send is now checked against the folded sprint state after its own refusals and before anything is appended, and a repeat is answered with the original's time and `"repeat": true`, and stored nowhere. A first send's answer is unchanged. Nothing new is stored, and a restart rebuilds what a repeat is judged from the log.

- A report is a repeat when the checked report equals the sprint's latest report (`sprints.repeated_report`: status, phase, milestone, tracker URL, issues, inbox, next, wait, pause, wait reason and pictures) and that report was stored at most 5 minutes before the console clock. The answer carries that report's `at`. The same report sent later is stored as before, since it is a new statement of where the sprint is.
- A reply is a repeat when its text equals any reply already stored to the same message (`sprints.repeated_reply`), with no time window, and the answer carries that reply's `at`. The `sprint.answered` fold keeps every reply with its time on the message (`Message.replies`), next to the latest `reply` and `reply_at`.

Rejected: a time window on replies (a reply is never meant twice); judging a repeat from the log rows rather than the fold (a second reading of the log under the lock); storing the repeat and marking it (the four rows were the fault).
