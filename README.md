# Coordination Skills

[简体中文](README.zh-CN.md) · [Repository mode](#repository-mode) · [Feature directory mode](#feature-directory-mode) · [Workflow](#workflow) · [Follow-up prompts](#follow-up-prompts)

Run independent coding tasks in parallel while one coordinator reviews the code, merges changes in stages and verifies the result. Tell the coordinator **what to build, where to start, how to test it and which branches it may update**.

![You set scope and permissions. The coordinator plans and verifies changes. Coding subagents work in isolation. Two directory layouts share the same Git tooling.](docs/diagrams/architecture.svg)

## Install

Run this where you plan to start your agent. Select your host and both skills when prompted:

```sh
npx skills add fengwk/coordination-skills
```

- [coding-coordination](skills/coding-coordination/SKILL.md) guides dependency planning, delegation, [code review](skills/coding-coordination/references/review-checklist.md) and integration testing.
- [git-workspace](skills/git-workspace/SKILL.md) prepares worktrees in batches, collects review evidence and previews local integration. Its CLI uses a POSIX shell, Python 3.8+ and Git. No third-party Python packages, system installs or project environment changes are needed. See [CLI usage and JSON output](skills/git-workspace/scripts/README.md).

The default install is project-local. Add `-g` to use the skills across projects. Check for existing skills with the same names before replacing them. For hosts without [skills CLI](https://github.com/vercel-labs/skills) support, load each `SKILL.md` as instructions and keep its companion files alongside it.

## Choose a starting directory

| Start in | Best for | Progress record |
| --- | --- | --- |
| [An existing Git repository](#repository-mode) | A fix, feature or refactor within a project | Integration workspace's `NOTES.md` |
| [A separate non-Git directory](#feature-directory-mode) | Keeping one feature's documents, branches and archives together across one or more repos | `TASK.md` at the feature root |

Paste one of the prompts below, replacing the example paths, branches and acceptance criteria. **Both allow local commits and internal merges on task branches. Neither authorizes updating the target branches.**

### Repository mode

Start your agent in the project. Small fixes can stay in place. For parallel changes, each slice gets an isolated `.workspace/<name>/` under the primary checkout.

```text
Use coding-coordination to implement date filtering for order queries and CSV export.
Start from dev in this repository. Include both dates and return the same orders
in the query and the export.

Check project rules and existing edits. Use git-workspace where isolation is needed.
Dispatch all ready, independent slices in parallel within the host's capacity.
Avoid conflicting writes and duplicate work. Review each diff, new file and test
result yourself. Fix and recheck gaps. Merge accepted work into the integration
branch, start newly unblocked work at once, then test the combined result.

Keep it simple and focused. Turn repeatable checks into unit or integration tests
with a brief comment explaining their intent. Commit only on dedicated task branches.
Return the candidate commit or local diff, checks and risks. Do not update dev,
push or publish.
```

### Feature directory mode

Create an ordinary directory outside your repositories, such as `~/work/orders/`, and start your agent there. **Do not run `git init`.** Supply paths to existing primary local checkouts, not remotes or linked worktrees.

```text
Use coding-coordination to implement order filtering from this non-Git feature root.
Backend api: /src/orders-api from dev. Frontend web: /src/orders-web from main.
Include both dates. The UI and CSV must return the same set of order IDs.

Read TASK.md if present. Check each repository's rules, workspaces and local edits.
Use git-workspace to register the repos and isolate writes. Keep decisions,
dependencies, progress and joint test results in TASK.md.
Agree on the API contract, then dispatch all ready work in parallel. Review actual
code and tests as each slice arrives. Resolve gaps and recheck. Merge within each
repo in stages and start newly unblocked slices without waiting for other work.

Keep changes simple and focused. Automate repeatable checks and comment on intent.
Commit only on dedicated task branches. Test the exact pair of candidate commits
and report their IDs, results and gaps. Do not update dev or main, push or publish.
```

The coordinator maintains `TASK.md`. The CLI manages repository mappings, worktrees and archives. You don't need to create this structure by hand:

```text
orders/
├── TASK.md                         # Feature decisions and acceptance checks
├── .git-workspace.json             # Local repository mappings
├── work/
│   ├── api/
│   │   ├── int/                    # Backend integration candidate
│   │   ├── query/                  # Query slice
│   │   └── export/
│   │       ├── NOTES.md            # Brief, progress and test evidence
│   │       └── worktree/           # Edit code and run tests here
│   └── web/ui/                     # A single writer can hand off a candidate directly
└── archives/                       # Records by repository, not code backups
```

## Workflow

**The dependency graph (DAG) decides when work starts. The branch tree decides where it merges.** Here, export C depends on query A, not UI B. Once A passes review and lands, C can start even if B needs another round of fixes.

![Query A and UI B start together. Integrating A unlocks export C while B is fixed and reviewed again. The coordinator compares order IDs across both candidates.](docs/diagrams/workflow.svg)

`api/int` and `web/ui` are workspace labels. The coordinator merges reviewed slices into their owning branch and tests each group before merging it into its parent. Across repositories there is no shared Git branch: record the exact commits and test them together. Recheck affected behavior if any candidate or target moves.

## Follow-up prompts

Send just what changed and what you now authorize. No need to repeat the initial brief.

- **Progress:** “Which slices are active, delivered, reviewed or blocked? Show revisions and test evidence. Report only; keep the plan unchanged.”
- **New requirement:** “Also cover date ranges spanning two months. Reuse relevant worker context and update only the affected code and tests. Continue unrelated work.”
- **Resume:** “Read TASK.md or the integration NOTES.md. Reconcile worktrees, commits and active workers. Continue from unmet acceptance checks without dispatching duplicate work.”
- **Authorize local integration:** “Check both candidates and targets for drift. Reverify any changes. Integrate the accepted api candidate into local dev and web into local main. Archive and release only merged workspaces this feature no longer needs. Do not push.”

Cross-repository updates are not atomic. If only some succeed, report the actual state of each target and preserve outstanding candidates. Do not roll back or force-push automatically.

## Hosts and optional shortcuts

Use the host's own subagent facilities. No particular role names or Pi extensions are required. Process individual results when available; otherwise use native batches or sequential calls. Without shared storage, transfer a patch and test evidence. Without safe write isolation, parallelize only read-only work. Changing directories does not guarantee that a host loads each repository's instructions or policies.

**Optional for Pi:** place [start-coding-repo.md](examples/pi/prompts/start-coding-repo.md) and [start-coding-feature.md](examples/pi/prompts/start-coding-feature.md) in `~/.pi/agent/prompts/` or a trusted project's `.pi/prompts/`. Run `/reload` in an active session. These templates are separate from skill installation. `$@` expands to the arguments after the command.

```text
/start-coding-repo Fix date boundaries from dev. Test a single-day query. Stop at review.
/start-coding-feature Implement TASK.md and test both repos together. Leave targets unchanged.
```
