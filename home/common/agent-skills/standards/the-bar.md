# The Bar

### B1. Defense in depth

Check every trust boundary on both sides: the outer check fails fast with a useful message, the inner one holds against a buggy or malicious caller.

### B2. Production-grade by default

Committed code holds no placeholder or half-wired path. A deliberate stub is visibly one and named in the architecture doc; a known limitation lives in docs, never in source.

### B3. Root causes

No catch to mute an error, no sleep to paper over a race, no special case to hide a wrong shape. Symptom-shaped evidence proves a mechanism wrong but not which knob is right: read the contract before building around an observation.

### B4. Single responsibility

One reason to change per file, module or function. Split when the second concern arrives, not when the file hurts; a `helpers` or `utils` module is a missing boundary.

### B5. DRY — knowledge, not keystrokes

Every policy, format, constant and contract has one authoritative home that the rest derives from. Deduplicate copies that must change together, not code that merely looks alike.

### B6. YAGNI

Build what was asked, well: no configuration, abstraction, shim or error handling for cases or callers that do not exist yet.

### B7. Framework-first

Before writing a custom X, check whether the framework has it; when it truly does not, raise the gap at a checkpoint instead of building around it quietly.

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

A test fails for one reason and asserts observable behaviour, such as the row written, never that a method was called; fixtures look like the values production carries. To check a guard that looks redundant with an upstream filter, remove it for the run and restore it: if no test turns red it was untested, and a guard B1 requires at a trust boundary stays.

At review three tests are findings: one whose subject is a mock or fake, one that pins wording no caller or person parses as a contract, and one that stays green with its behaviour broken. Break that behaviour and watch which assertion turns red; if none does, the test is cut or rewritten.

### B15. Verify before claiming done

Run it and show the behaviour. Neither the absence of an error nor a plausible diff is evidence of success. State what you ran and what it printed, or that you did not verify.

### B16. Test runs leave nothing behind

A test run creates what it uses, removes it when it ends, takes no fixed port and leaves nothing behind. ([decision](https://github.com/fagenorn/nix-config/issues/1417))

### B17. Files stay under 1,500 lines

No source file but a declared test is over 1,500 lines; one that crosses or grows over it reports a finding with its merge-base trend, and the console page gzip bytes report beside its lines. ([decision](https://github.com/fagenorn/nix-config/issues/1422))

### B18. Comments say why the code is as it is

A comment states in the present tense a constraint, invariant or consequence a reader would not guess; it does not restate the code, tell its history or name an issue or pull request. It may cite a decision-record id, a rule id, or on a workaround an upstream bug link with the condition for removing it. ([decision](https://github.com/fagenorn/nix-config/issues/1420))

### B19. Comments stay short

A comment block is at most five lines of at most 120 characters; a module docstring or file header is exempt. A why that needs more room is a decision record. ([decision](https://github.com/fagenorn/nix-config/issues/1420))

### B20. No TODO or FIXME

Committed code carries no `TODO` and no `FIXME` comment: unfinished work is an issue on the tracker. ([decision](https://github.com/fagenorn/nix-config/issues/1420))

### B21. Decision records stay under 1,500 bytes

A decision record is at most 1,500 bytes; one that is added or grows over it reports a finding against the merge base. ([decision](https://github.com/fagenorn/nix-config/issues/1428))

### B22. A decision record is a title and one paragraph

After its title a decision record is one paragraph: no heading, status line, list or second paragraph. Breaches are judged against the merge base, which carries the records written before the rule. ([decision](https://github.com/fagenorn/nix-config/issues/1428))

### B23. No skipped or disabled test is added

The count of tests a framework skips, disables, focuses away or excludes may not rise against the merge base. ([decision](https://github.com/fagenorn/nix-config/issues/1421))

### B24. No two tests share a body

The count of tests whose body, minus comments and whitespace, repeats another's may not rise against the merge base: give the case to the first test as data. ([decision](https://github.com/fagenorn/nix-config/issues/1421))

### B25. Instruction surfaces stay in budget

No instruction surface grows past its platform budget, and one already over it may not grow. A SKILL.md body over 500 lines or a reference over 100 reports. ([decision](https://github.com/fagenorn/nix-config/issues/1422))

### B26. A path's routed set stays within 24 KB

The bar, shards and area decision index routed for one path total at most 24 KB; a path over it reports a finding against the merge base, as do the per-file measures the lint prints. ([decision](https://github.com/fagenorn/nix-config/issues/1419))
