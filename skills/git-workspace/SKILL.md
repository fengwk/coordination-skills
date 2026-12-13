---
name: git-workspace
description: Manage isolated Git worktrees and handoff notes in one repository or a shared feature directory. Use to create or inspect coding workspaces, fast-forward a local target to a verified commit, or archive records and safely remove owned worktrees.
---

# Git workspace

One workspace is one branch, one linked checkout (`worktree/`) and a sibling `NOTES.md`. Give it one writer at a time. Isolate builds, ports and test data too. A small edit with no isolation or handoff requirement needs no workspace.

Use `scripts/git-workspace-cli` from **this installed skill**. In the examples, `ws` means its absolute path, not a global command. Run from the repository or feature directory as indicated, quoting paths. Use the host's working-directory option when available. The CLI needs a POSIX shell, Python 3.8+ and Git. It does not decide acceptance, run project tests, fetch, push or publish.

## Choose one layout

**Repository.** Run in the existing Git repository. No initialization is needed. The CLI uses the primary checkout, keeps records under `.workspace/<name>/`, creates `worktree/<name>` branches and locally excludes `.workspace/` without editing the project's `.gitignore`.

```sh
ws list
ws create --workspace-name query --base-ref dev \
  --goal 'Add a date filter' --acceptance 'Both date boundaries are tested'
ws status --workspace-name query
```

**Feature directory.** Run in an explicitly chosen, trusted, non-Git directory separate from the source repositories. Register existing primary checkout roots (real paths, not symlinks, linked worktrees or remote URLs). Verify the repository paths before use: this directory can direct Git operations in other repositories. Do not assume a copied mapping is authorized.

```sh
ws init --id orders --repo api="/path/to/api" --repo web="/path/to/web"
ws create --repo api --workspace-name int --base-ref dev \
  --goal 'Integrate filter changes' --acceptance 'API contract tests pass'
ws create --repo api --workspace-name query --base-ref worktree/orders/api/int \
  --goal 'Add a date filter' --acceptance 'Both date boundaries are tested'
ws list
ws list --repo api
ws status --repo api --workspace-name query
```

- `.git-workspace.json` maps the stable feature ID and aliases to local repositories. Repeating `init` with the same ID can add repositories without replacing an existing mapping. Pick distinct IDs for simultaneous efforts in a repository; avoid IDs already used as `worktree/<id>` branches. Do not move active worktrees or edit the mapping to resolve a collision.
- In the feature root, `list` groups workspaces by repository. Pass `--repo <alias>` to scope each other operation, **including integration and release**. Workspaces live under `work/<alias>/<name>/` on branches `worktree/<id>/<alias>/<name>`. This does not check out a different branch in the source directory or require its `.workspace/`.
- A repository alias is not a Git remote. Each repository has its own base, target, verification and recovery branch. Keep joint test evidence outside the workspaces being retired.

## Create, hand off and resume

Use simple unique slugs for workspace names, IDs and aliases. `--base-ref` resolves to a commit; a local branch also becomes the upstream. Use the actual parent workspace branch as a child's base to link shared context and show the hierarchy in `list`. Add repeatable `--acceptance`, `--boundary` and `--context` arguments as needed. Start project commands in the printed `Workspace workdir`, not in the record directory.

| `NOTES.md` section | Owner and contents |
|---|---|
| Header | CLI: baseline ref, commit, branch and parent context if applicable |
| Goal, Acceptance, Boundaries, Context | Coordinator: outcome, checks, permissions, resources, starting points and relevant known facts |
| Progress | Implementer: work done, next step and blockers before stopping |
| Delivery | Implementer: commit, actual checks and results, deviations and gaps |

Keep shared facts once, in the parent's Context or a linked feature document. Keep code and build products in `worktree/`; keep handoff evidence that should be archived **beside** that directory. A cancellation is not a successful delivery.

To resume, read the notes, inspect the workspace and check for active writers. `status` can infer the workspace from inside its checkout. `list` and `status` show Git facts: HEAD, upstream relation and uncommitted changes. `merged` describes reachability, not review or business acceptance. Inspect unexpected ownership, missing worktrees or an in-progress Git operation before attempting a write.

## Integrate an authorized, verified revision

Prepare and test the combined candidate in isolation. Record the full **target commit T it contains** and the full **verified candidate HEAD C**. In repository mode omit `--repo api` from these examples.

```sh
ws integrate --repo api --workspace-name int --target dev \
  --expected-target "$T" --expected-head "$C"
```

This only fast-forwards a local branch. It checks both tips and ancestry, rejects dirty or busy checkouts and updates an existing target checkout with its index. It does not merge divergent work, resolve conflicts, stash or clean up. If either revision changes, review and verify the new result; do not simply substitute new IDs. After an error inspect the target before retrying: a post-merge check can fail after the branch moved.

Workspace writes serialize on the Git common directory across cooperating callers, including other worktrees. A bounded lock wait does not protect against independent Git commands. Do not delete a lock or treat it as a substitute for one writer per checkout.

## Archive and release

Release only owned, authorized workspaces, children before parents. Stop writers, services and builds first. Save edits and any needed ignored outputs. Make sure no remaining work depends on the directory. Run from outside the workspace being removed:

```sh
# Plan removal and branch deletion only if the named target contains its tip.
ws release --repo api --workspace-name query --merged-into worktree/orders/api/int

# Alternatively, plan removal but keep the branch, e.g. after cancellation.
ws release --repo api --workspace-name query
```

Check the source, recovery target, archive, records and **ignored paths to discard**. Run the printed command with `--confirm` from the same root only if the plan is intended and authorized. A changed plan requires fresh review. Never delete branches by prefix or bypass a failed check.

Records are copied and verified before removing the checkout. The archive contains `archive.json` (revisions, recovery information, file hashes and discarded paths) and `records/` (all workspace materials except `worktree/`). Find it at `.workspace/.archives/<stamp>-<name>/` or `archives/<alias>/<stamp>-<name>/`. Links and special files in the records prevent release. If cleanup fails after publication, inspect both the archive and remaining workspace; do not force deletion.

**An archive is not a code backup.** Recover a retained commit with `git worktree add -b <new-branch> <new-path> <commit>`. Keep an unmerged branch until another recovery copy is secured and verified. The archive does not save drafts in the checkout. Do not remove the checkout manually: feature-directory release needs the registered worktree to verify ownership.

For maintenance and regression tests see [the CLI guide](scripts/README.md).
