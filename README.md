# Coordination Skills

[简体中文](README.zh-CN.md) · [Working directory](#working-directory) · [Workflow](#workflow) · [Follow-up prompts](#follow-up-prompts)

Run independent coding tasks in parallel while one coordinator reviews the code, merges changes in stages and verifies the result. Tell the coordinator **what to build, where to start, how to test it and which branches it may update**.

![You set goals and permissions. The coordinator plans and verifies changes. Coding subagents work in isolation under one root.](docs/diagrams/architecture.svg)

## Install

Run this where you plan to start your agent. Select your host and both skills when prompted:

```sh
npx skills add fengwk/coordination-skills
```

- [coding-coordination](skills/coding-coordination/SKILL.md) guides dependency planning, delegation, [code review](skills/coding-coordination/references/review-checklist.md) and integration testing.
- [git-workspace](skills/git-workspace/SKILL.md) prepares worktrees in batches, collects review evidence and previews local integration. Its CLI needs a POSIX shell, [uv](https://docs.astral.sh/uv/) and Git 2.36+. uv supplies Python and runs the standard-library script in its own cached environment, leaving your project and system environments untouched. See [JSON contract](skills/git-workspace/references/json-contract.md) and [maintainer guide](skills/git-workspace/scripts/README.md).

The default install is project-local. Add `-g` to use the skills across projects. Check for existing skills with the same names before replacing them. For hosts without [skills CLI](https://github.com/vercel-labs/skills) support, load each `SKILL.md` as instructions and keep its companion files alongside it.

## Working directory

**The root determines where files live. The repository determines where branches live.** Inside a Git repository, its primary checkout is the root and that repository is available automatically. You can also choose an ordinary directory outside Git as your root. No `git init` needed.

To start in a standalone directory or add other repositories, give the agent the paths of trusted local primary checkouts. It can register them at the root without moving existing workspaces. Here `ws` denotes the skill's bundled `git-workspace-cli`. This example registers `api` and `web`:

```sh
ws init --repo /src/api --repo web=/src/storefront
ws list
```

Names default to the directory name. Use `NAME=PATH` to disambiguate. Verify the paths before use; remotes, symlinks and linked worktrees are not valid bindings. Extra bindings live in `.workspace/config.json`.

Each workspace lives directly under `.workspace/<name>/` on branch `worktree/<name>`. Names must be unique in the root and branches available in the chosen repository. Specify `--repo` when creating a workspace would otherwise be ambiguous. Address existing workspaces by name. Give each checkout one writer. Use `NOTES.md` for handoffs and `worktree/` for code and tests. Archives in `.workspace/.archives/<stamp>-<name>/` preserve records, not code backups. Small edits that need no isolation can stay in place.

If the plan is agreed, say **“Use coding-coordination to implement the plan. Stop at review.”** For a fresh session, adapt this brief:

```text
Use coding-coordination here to add order date filters.
Backend api: /src/api from dev. Frontend web: /src/storefront from main.
Include both dates. With the same filters, the UI and CSV must return the same order IDs.
Local commits and merges on workspace branches only. Stop at review; do not update dev or main or push.
```

Use the parent workspace's `NOTES.md` or any nearby document for the overall design and coordination notes. For cross-repository tests, reuse an existing design document under the root to record the candidate revisions and results. No separate brief file is required.

## Workflow

**The dependency graph (DAG) decides when work starts. The integration tree decides where it merges.** Query A and UI B can start together. Export C needs the reviewed query change, not the UI; it can start once A lands even if B needs fixes.

![Query A lands in order-results and unblocks export C independently of UI B. The coordinator tests both repositories' candidates together.](docs/diagrams/workflow.svg)

In this example, the API work has three workspace levels. Every name on the right-hand list is directly under `.workspace/`, regardless of repository or upstream. Each contains its own `NOTES.md` and `worktree/`.

| Integration tree (simplified `ws list`) | On disk |
| --- | --- |
| <pre>api · dev<br>└── order-dates<br>    └── order-results<br>        ├── order-query (A)<br>        └── order-export (C)<br>web · main<br>└── order-ui (B)</pre> | <pre>.workspace/<br>├── order-dates/<br>├── order-results/<br>├── order-query/<br>├── order-export/<br>└── order-ui/</pre> |

`ws list` groups by repository and follows Git upstreams. To create a child, give `--base-ref` the actual parent branch: for example, `worktree/order-results` for `order-query`. Any workspace can be split further. Add an intermediate layer only when it has its own joint acceptance check: here `order-results` verifies query/CSV parity before `order-dates` verifies the full API contract.

Review each slice before merging it and test each group before merging it into its parent. Across repositories there is no shared Git branch: record the exact `order-dates` and `order-ui` commits and test them together. If a candidate or target moves, recheck the affected behavior.

## Follow-up prompts

Send just what changed and what you now authorize. No need to repeat the initial brief.

- **Progress:** “Which slices are active, delivered, reviewed or blocked? Show revisions and test evidence. Report only; keep the plan unchanged.”
- **New requirement:** “Also cover date ranges spanning two months. Reuse relevant worker context and update only the affected code and tests. Continue unrelated work.”
- **Resume:** “Read the design and relevant `NOTES.md`. Reconcile worktrees, commits and active workers. Restore missing repository bindings only as needed, after checking the trusted local paths. Continue from unmet acceptance checks without dispatching duplicate work.”
- **Authorize local integration:** “Check both candidates and targets for drift. Reverify any changes. Integrate the accepted `order-dates` into local `dev` and `order-ui` into local `main`. Archive and release only owned, merged workspaces no longer needed. Do not push.”

Preview each local fast-forward and verify the exact candidate and target commits. Apply only with authorization. Review the release plan before confirming; retain a recovery branch for any unmerged code not backed up elsewhere. Cross-repository updates are not atomic. If only some succeed, report each target's actual state and keep outstanding candidates for later recovery. Do not roll back or force-push automatically.

## Hosts and optional shortcut

Use the host's own subagent facilities. No particular role names or Pi extensions are required. Process individual results when available; otherwise use native batches or sequential calls. Without shared storage, transfer a patch and test evidence. Without safe write isolation, parallelize only read-only work. Changing directories does not guarantee that a host loads each repository's instructions or policies.

**Optional for Pi:** place [start-coding.md](examples/pi/prompts/start-coding.md) in `~/.pi/agent/prompts/` or a trusted project's `.pi/prompts/`. Run `/reload` in an active session. The template is separate from skill installation. `$@` expands to the arguments after the command.

```text
/start-coding Fix date boundaries from dev. Test a single-day query. Stop at review.
```
