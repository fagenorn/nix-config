Issue {{run.issue}} was merged as {{read.merge_commit}} with criteria still open. Draft the verification checks that hold it. Change nothing and run nothing but read-only git.
The diff to ground them in is the merge commit: git show {{read.merge_commit}}, and git diff {{read.merge_commit}}^1 {{read.merge_commit}}.
The open criteria, each with its id, kind and text: {{hold-facts.open}}
The verification command ids a check may run unattended: {{hold-facts.verification}}
The criterion ids already answered, which need no check (the owner's look approved them, or an evidence criterion's posted result was found): {{hold-look.answered}}

For each open criterion not in that answered list, write exactly one check of the verify block grammar of ~/.agents/standards/acceptance-planning.md (its "Verify block fields"), with ac set to the criterion id.
- A code or evidence criterion gets kind evidence and never an ask or act run, with one exception below. When the check runs a command unattended, prefer one of the verification ids above, or a committed script or a built-in probe. A command the contract declares that is not in that list may be held too, whatever its effects: the runner asks the owner to perform it by hand when its trigger fires. A command the contract does not declare is refused.
- An evidence criterion whose measure clause ends in `command:` followed by prose (not a command id), such as `command: a sign-up and a second sign-in with an owner-controlled Google account`, gets a check of kind human with a run that has an ask (never kind evidence, never an act), host any and a reason from R3's list (senses, hands, credentials, money or taste) that names why only a person can do it. The ask says in plain words what the person is to do and what they should see. It is the one evidence criterion that gets an ask.
- A human criterion gets kind human, a run with an ask or act, and a reason.
Return each check as its JSON text in the check member of one written entry, with ac its criterion id. Answer verdict drafted when every such criterion has a check.
If a criterion cannot get a check, answer verdict blocked, with written empty or partial and detail saying which criterion and why.
