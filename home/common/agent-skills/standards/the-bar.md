# The Bar

### B1. Defense in depth

Every trust boundary is checked on both sides. The outer check exists for experience — fail fast, say something useful; the inner one for correctness, because a malicious or buggy caller must not be able to bypass it.

### B2. Production-grade by default

Committed code carries no placeholder to be filled, no half-wired path. Incomplete work is finished or deleted before commit; a deliberate stub is *visibly* a stub and is named in the architecture doc. Known limitations belong in docs, never in source.

### B3. Root causes

No catch to mute an error, no sleep to paper over a race, no special case to hide a wrong shape. Symptom-shaped evidence proves a mechanism wrong but not which knob is right: read the contract before building around an observation.

### B4. Single responsibility

One file, module or function, one reason to change. Split **when the second concern arrives, not when the file hurts**. Boundaries follow domain operations, not code kinds; a `helpers` or `utils` module is a missing boundary.

### B5. DRY — knowledge, not keystrokes

Every policy, format, constant and contract has one authoritative home; everything else derives from it or links to it. Two call sites that merely *look* alike are not duplication; extracting them is speculative abstraction. Deduplicate when copies must change together.

### B6. YAGNI

Build the capability asked for, well. No configuration, abstraction, compatibility shim or error handling for cases that cannot happen yet or callers that do not exist.

### B7. Framework-first

If the design starts with "we'll write a custom X that…", the framework probably has it — check before building. When it truly doesn't, raise the gap at a checkpoint rather than build around it quietly.

### B8. Maintainability over cleverness

Name for intent, not implementation. Keep units short enough to read unscrolled.

### B9. Moves keep their history

Relocate and rename through the VCS's own move so `--follow` still works, and re-point every *living* document in the same commit. Point-in-time records — decisions, past plans, published reports — keep their paths.

### B10. Truthful terminal states

A run that did no work is Failed, not Completed, and a swallowed inner failure must not present as success. Log the original error before any swallow, translate or rethrow.

### B11. The log stream is the debugger

If diagnosing a failure needed a temporary print or an attached debugger, the missing log line *is* the bug — add the call that should have been there and leave it in; probes never ship. Structured named fields beat interpolated prose, and an external call logs its response body on failure.

### B12. Fail loud

At a closed-set dispatch site — an enum switch, a discriminated union, a registry lookup, a parsed variant — the default branch throws.

### B13. Token economy

The agent-facing surface is scarce: design for that. Few tools and few parameters, since each is a failure site; short stable handles, not raw identifiers, in anything a model reads or writes; standing instructions paid once in a prompt, never re-injected per turn. Prefer input forms a model emits reliably — a short relative form over a precise absolute one — and let defaults absorb the common case. When a surface grows, check what fraction of it is signal rather than plumbing.

### B14. Tests that can fail

A test earns its place by failing for one reason. Assert observable behaviour, such as the row written, never that a method was called. Shape fixtures like the values production carries, not the shortest string that parses, or a consumer bug and a matching shortcut in the assertion cancel out. When a guard's boundary is redundant with a filter upstream of it, delete the guard and ask which test turns red; if none does, the guard is untested.

At review, three kinds of test are findings: one whose subject is a mock or fake rather than the code, so it passes with the code deleted; one that pins wording — a record's, docstring's, prompt's or message's — unless a caller or a person parses the message as a contract; and one that stays green with the behaviour it names broken. Break that behaviour and watch which assertion turns red; if none does, the test is cut or rewritten.

### B15. Verify before claiming done

Run it and show the behaviour. Neither the absence of an error nor a plausible diff is evidence of success. State what you ran and what it printed, or that you did not verify.

### B16. Test runs leave nothing behind

A test run creates what it uses, removes it when it ends, takes no fixed port and leaves nothing behind. ([decision](https://github.com/fagenorn/nix-config/issues/1417))

### B17. Files stay under 1,500 lines

No source file is over 1,500 lines: a model reads a file in one piece. A test file the project declares in its test paths is not counted. A file that crosses or grows over it reports a finding with its trend against the merge base and fails no change. Extra measure: console page gzip bytes. ([decision](https://github.com/fagenorn/nix-config/issues/1422))

### B18. Comments say why the code is as it is

A comment states in the present tense a constraint, an invariant or a consequence a reader would not guess; it does not restate the code, tell how the code came to be or name an issue or pull request, which reports a finding. It may cite a decision-record id, a rule id in an enforcer or a suppression, and on a workaround an upstream bug link with the condition for removing it. ([decision](https://github.com/fagenorn/nix-config/issues/1420))

### B19. Comments stay short

A comment block is at most five lines, each at most 120 characters; a module docstring or file header is exempt from this cap but not from B18. A why that needs more room is a decision record, cited by its id. A reviewer judges comments, so a longer block or line reports a finding. ([decision](https://github.com/fagenorn/nix-config/issues/1420))

### B20. No TODO or FIXME

Committed code carries no `TODO` and no `FIXME` comment: unfinished work is an issue on the tracker. ([decision](https://github.com/fagenorn/nix-config/issues/1420))

### B21. Decision records stay under 1,500 bytes

A decision record is at most 1,500 bytes, which a model reads whole. A record that grows over it reports a finding against the merge base and fails no change. ([decision](https://github.com/fagenorn/nix-config/issues/1428))

### B22. A decision record is a title and one paragraph

After its title header a decision record holds one paragraph and nothing else: no section heading, status line, list, second paragraph or numbered sub-decision. Each record's breaches are judged against the merge base, which carries the records written before the rule; an added record has none. ([decision](https://github.com/fagenorn/nix-config/issues/1428))

### B23. No skipped or disabled test is added

A test its framework skips, disables, focuses away or excludes proves nothing while it looks like coverage. The count of them may not rise against the merge base. ([decision](https://github.com/fagenorn/nix-config/issues/1421))

### B24. No two tests share a body

A test whose body, minus comments and whitespace, repeats another's adds cost without a check: give the case to the first test as data. The count of copies may not rise against the merge base. ([decision](https://github.com/fagenorn/nix-config/issues/1421))

### B25. Instruction surfaces stay in budget

No instruction surface may grow past its platform budget, which no project sets, and one already over it may not grow at all. The budget fails: every session pays it in tokens. A SKILL.md body over 500 lines or a reference over 100 reports. ([decision](https://github.com/fagenorn/nix-config/issues/1422))

### B26. A path's routed set stays within 24 KB

The bar, the shards and the area decision index routed for one path total at most 24 KB. A path over it reports a finding against the merge base and fails no change. Extra measures: a shard over 8,192 bytes, a heading over 100 characters, the index over 40 lines, a hint over 60, the map over 150, an area over its `budget:`. ([decision](https://github.com/fagenorn/nix-config/issues/1419))
