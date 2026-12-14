---
name: git-workspace
description: Manage isolated Git worktrees and handoff records for one or more local repositories. Use to create or inspect workspaces, collect review evidence, plan and apply a verified local fast-forward, or archive records and release owned worktrees.
---

# Git workspace

A **root** holds workspaces. A **repository** supplies branches and commits. A **workspace** is one local branch, one linked checkout and the records beside it. Any workspace can have children. Give each checkout one writer at a time and isolate builds, ports and test data. A small change with no isolation or handoff needs no workspace.

`ws` below stands for the absolute path to this skill's `scripts/git-workspace-cli`. Run it at the root or in a managed checkout; use `ws --help` or `ws <command> --help` for full options. It needs a POSIX shell, uv and Git 2.36+. You must verify authorization and test results. The CLI checks Git state; it does not enforce the boundaries written in notes, run tests or push.

## Find or bind repositories

Use a primary checkout or an ordinary directory outside Git as the root. A primary checkout includes its own repository automatically. For a fresh directory or to add repositories, register their primary checkouts **at the root**. Use `ws list` to inspect existing work before creating more. Use trusted real paths, not symlinks, linked worktrees or remote URLs. Check any existing bindings before authorizing writes in other repositories.

```sh
ws init --repo /src/orders-api --repo /src/orders-web
ws list
```

`init` adds bindings to `.workspace/config.json` without changing existing ones. Names default to directory names; use `--repo NAME=PATH` to disambiguate. In a Git root, `.workspace/` is excluded locally without editing the project's `.gitignore`.

- `list` groups workspaces by repository. Run it from the root to inspect all bound repositories and catch unregistered `.workspace/` directories; `list --repo orders-api` or running inside a managed checkout limits the view to one repository.
- `create` needs `--repo NAME` only when the root has multiple repositories and the current checkout does not determine one.
- Address existing workspaces by name. Inside a checkout, the current workspace and repository are the defaults. If ownership is ambiguous or a repository is unavailable, inspect the intended workspace from the root with `ws status --repo NAME --workspace-name WORKSPACE`. Run from the root to operate on another repository.

Use text for compact answers, or append `--json` for automation (see [the JSON contract](references/json-contract.md) for field definitions). Exit `0` means success, `1` means partial results or check findings, `2` means an error. Inspect partial writes before retrying. An incomplete list is not evidence that other work stopped.

## Create a workspace

```sh
ws create --repo orders-api --workspace-name orders --base-ref dev \
  --goal 'Filter orders by date' --acceptance 'Query and CSV return the same order IDs'
ws status --workspace-name orders
```

Choose a descriptive name such as `order-query` using ASCII letters, digits, dots, underscores or hyphens. Names must be unique across the root ignoring case. Use the original spelling in commands. The branch `worktree/<name>` must also be free in its Git repository, including when other roots use that repository. Creation checks registrations in all bound repositories; a missing directory does not free its name. Inspect collisions instead of overwriting work. Run project commands in the printed `Workspace workdir`.

```text
.workspace/
├── orders/
│   ├── NOTES.md
│   └── worktree/
├── order-query/
├── order-export/
└── csv-escaping/
```

## Split without moving the parent

Use the parent branch or a full commit ID as `--base-ref`, not `HEAD`, `@`, tags or revision expressions. A short branch name selects the local branch before a remote-tracking branch; use `refs/heads/...` or `refs/remotes/...` to specify which. Only a local branch becomes the upstream. The starting commit is pinned separately. `list` follows upstream relationships, not directory nesting or name prefixes. The CLI links the parent's shared context when the parent belongs to this root and repository.

For ready siblings in one repository, supply one JSON array with `--batch -` or `--batch FILE`. All bases must already exist. Keep input files outside the checkout.

```sh
ws create --repo orders-api --batch - <<'EOF'
[
  {"name":"order-query","base_ref":"worktree/orders","goal":"Filter orders","acceptance":["Both date boundaries are included"]},
  {"name":"order-export","base_ref":"worktree/orders","goal":"Export matching orders","acceptance":["CSV fields round-trip"]}
]
EOF
ws create --repo orders-api --workspace-name csv-escaping --base-ref worktree/order-export \
  --goal 'Escape CSV fields' --acceptance 'Quotes and commas round-trip'
ws list
```

This yields `orders` with children `order-query` and `order-export`, and `csv-escaping` under `order-export`. All four directories are peers. Any further split follows the same rule. Create a group only when the combined changes need verification before entering the parent.

The CLI preflights the entire batch and pins its bases before any checkout. A runtime failure stops at the failed item without rolling back earlier work. Inspect partial files and resume only what remains. Optional `boundary` and `context` arrays correspond to repeatable `--boundary` and `--context` arguments.

## Hand off and resume

| `NOTES.md` section | Responsibility |
|---|---|
| Header | CLI: repository, branch, starting ref and commit, parent context when available |
| Goal, Acceptance, Boundaries, Context | Coordinator: outcome, checks, permissions, starting points and shared facts |
| Progress, Delivery | Workspace owner: work done, blockers, commit or patch, checks and outcomes, gaps |

Keep code and builds in `worktree/`. Keep designs, coordination records and evidence to archive beside it. Link shared material rather than copying it. When a workspace receives contributions, its owner records the combined result. Keep cross-repository evidence outside any workspace due for release; in a Git root, once `ws init` or `ws create` has excluded `.workspace/`, put shared notes in a plain file directly under `.workspace/` rather than a non-hidden subdirectory, which `list` reports as an unregistered workspace.

Use `status` for full revisions and paths. `at base` means HEAD is still at the recorded starting commit; `merged` means the upstream contains HEAD. Neither proves review or acceptance. Reconcile records with actual files, branches and live writers.

## Review and integrate

```sh
ws review --workspace-name order-query
ws integrate --workspace-name order-query --target worktree/orders --plan
```

Freeze writes. Use the reported commands to inspect the actual committed diff from the recorded base, then staged, unstaged and untracked files. Untracked contents are not included. A clean `diff --check` does not establish correctness.

The plan previews both tips. Review and test that exact pair. Only when authorized, run the printed command from its indicated root with both full IDs (`--expected-target`, `--expected-head`). Integrate children into their parent, verify the combined result, and repeat upward. A repository target needs its own authorization.

`integrate` only fast-forwards a local branch (pass its short name without `refs/heads/`) and updates its checkout and index if present. It rejects divergent history and dirty or busy checkouts. When the target has diverged, merge the target into the candidate checkout, resolve conflicts, review and test the combined commit, then re-plan and run `integrate`. Inspect the target after errors: a hook or post-merge check can fail after the branch moved. The CLI serializes cooperating Git writers, not independent Git commands. Do not delete lock files.

## Archive and release

Release only authorized workspaces you own, children first. A checked-out child that still tracks the parent blocks its release. Stop writers, services and builds. Preserve edits and useful ignored outputs. Check that no remaining work depends on the directory. From the root, request one preview:

```sh
# Remove the checkout and delete the branch only if its parent contains the tip.
ws release --workspace-name order-query --merged-into worktree/orders

# Or keep the branch, for example after cancellation.
ws release --workspace-name order-query
```

Check the exact workspace, recovery target, archive, records and **ignored paths to discard**. Run the printed `--confirm` command from the same root only if the plan is intended and authorized. Review any changed plan afresh. Never remove the checkout manually: the Git registration proves ownership.

The CLI verifies the archive before removing the checkout. `.workspace/.archives/<stamp>-<name>/` contains `archive.json` with recovery details and hashes, and `records/` with all materials except `worktree/`. Nested Git checkouts, links and special files in records prevent release. If cleanup fails, inspect the published archive and remaining workspace rather than forcing removal.

**An archive is not a code backup.** Keep an unmerged branch until another recovery copy is verified. Recover a retained commit with `git worktree add -b <new-branch> <new-path> <commit>`.

For CLI internals and tests see [the maintainer guide](scripts/README.md).
