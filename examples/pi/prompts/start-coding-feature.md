---
description: Start or resume coding in a non-Git feature directory across one or more repositories
argument-hint: "[feature, local repository paths and bases, joint acceptance checks]"
---
Use `coding-coordination` to implement the agreed change from this non-Git feature directory. Do not run `git init` here. Read `TASK.md` if present, reconcile existing workspaces and record the scope, per-repository bases, dependencies and joint checks in `TASK.md`. Confirm missing repository choices before writing to them.

- Check each repository's rules and existing edits. Use `git-workspace` to register the primary local checkouts and isolate work under `work/<alias>/<name>/`. Keep per-slice handoffs in `NOTES.md`.
- Agree on shared contracts first. Dispatch all ready independent slices within host limits. Isolate writes, ports and test data. Keep each implementation with its callers and automated tests.
- Review each actual diff, new files and test evidence yourself. Resolve gaps, merge accepted work within its repository and start newly unblocked slices immediately. Keep changes simple and focused. Capture repeatable checks as unit or integration tests with a brief intent comment. Explain any remaining manual steps.
- Verify the exact candidate commits together. If a revision changes, repeat affected checks. Record revisions, results, blockers and remaining workspaces in `TASK.md`.

You may commit locally only on dedicated task branches. Unless I separately authorize specific target updates, stop at the verified candidates. Do not push or publish.

$@
