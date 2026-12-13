---
description: Start coding in the current repository, with isolated work and a reviewed candidate
argument-hint: "[change, base branch, acceptance checks and constraints]"
---
Use `coding-coordination` to implement the agreed change in this repository. Follow the project's instructions, check the baseline and preserve existing edits. Resolve only material gaps before starting the affected work.

- Use `git-workspace` for isolation and handoffs under `.workspace/`. Reuse existing work when resuming. For a small, safe change, avoid unnecessary worktrees.
- Dispatch ready, independent slices in parallel within host limits. Isolate writes and test resources. Keep implementation, affected callers and automated tests together.
- Review the actual diff, new files and test evidence yourself. Fix and recheck gaps. Merge accepted slices into their integration branch and start newly unblocked work without waiting for unrelated slices. Verify the combined behavior.
- Prefer the simplest complete change. Avoid unrelated refactors. Capture repeatable checks as unit or integration tests with a brief intent comment. Explain any remaining manual steps.

You may commit locally only on dedicated task branches. Unless I separately authorize a target update, stop at the reviewed candidate. Report the revisions or local diff, checks run, gaps and remaining workspaces. Do not push or publish.

$@
