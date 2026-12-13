---
name: git-workspace
description: Manage Git worktrees and handoffs in a repository or feature directory. Use to prepare parallel coding workspaces, collect changes for review, plan and apply a verified local fast-forward, or archive records and release owned worktrees.
---

# Git workspace

One workspace is one branch, one linked checkout (`worktree/`) and a sibling `NOTES.md`. Give it one writer at a time. Isolate builds, ports and test data too. A small edit with no isolation or handoff requirement needs no workspace.

`ws` below means the absolute path to this skill's `scripts/git-workspace-cli`, not a global command. Run it from the indicated directory. It needs a POSIX shell, uv and Git 2.36+; uv supplies Python. It does not run tests, judge acceptance or push.

Use plain text for compact answers. Append `--json` to a command for automation. Exit `0` means the operation succeeded, `1` means incomplete results or diff findings (inspect the output), `2` means an error. Never infer completion from a Git status or retry a partial write blindly.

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

## Prepare ready slices

For several independent slices in **one repository**, pipe a JSON array to `--batch -`. Omit `--repo api` in repository mode. Each base must already exist; do not include a parent and a child based on that new parent in the same request.

```sh
ws create --repo api --batch - <<'EOF'
[
  {"name":"filters","base_ref":"worktree/orders/api/int","goal":"Validate filters","acceptance":["Invalid dates fail"]},
  {"name":"csv","base_ref":"worktree/orders/api/int","goal":"Escape CSV cells","acceptance":["Quotes round-trip"],"boundary":["CSV encoder only"]}
]
EOF
```

The CLI preflights the entire input and pins the bases before creating any workspace. A runtime failure stops the batch without rolling back earlier items. Inspect the failed item, including any partial files, and do not recreate successful ones. `boundary` and `context` are optional arrays of strings. `--batch FILE` also works; keep the file outside the checkout so it stays clean.

## Hand off and resume

Use simple unique slugs for workspace names, IDs and aliases. `--base-ref` resolves to a commit; a local branch also becomes the upstream. Use the actual parent workspace branch as a child's base to link shared context and show the hierarchy in `list`. Add repeatable `--acceptance`, `--boundary` and `--context` arguments as needed. Start project commands in the printed `Workspace workdir`, not in the record directory.

| `NOTES.md` section | Owner and contents |
|---|---|
| Header | CLI: baseline ref, commit, branch and parent context if applicable |
| Goal, Acceptance, Boundaries, Context | Coordinator: outcome, checks, permissions, resources, starting points and relevant known facts |
| Progress | Implementer: work done, next step and blockers before stopping |
| Delivery | Implementer: commit, actual checks and results, deviations and gaps |

Keep shared facts once, in the parent's Context or a linked feature document. Keep code and build products in `worktree/`; keep handoff evidence that should be archived **beside** that directory. A cancellation is not a successful delivery.

Use `list` for the tree and `status` for full revisions and paths. Indentation shows the upstream workspace. `at base` means HEAD is still at the recorded starting commit, though the upstream may have moved on. `merged` means the upstream contains HEAD; neither label reflects review. On resumption, reconcile notes with the checkout and active writers. Inside a registered checkout, omit the workspace name and repository selector for `status` or `review`.

## Collect review evidence

```sh
ws review --repo api --workspace-name query
```

Freeze writes. Compare the recorded creation commit to HEAD, then inspect staged, unstaged and untracked changes separately. Use the reported commands to read the actual diffs and inspect new files; untracked contents are not included. A clean `diff --check` does not prove correctness. Verify the code and tests yourself.

## Integrate an authorized, verified revision

Prepare the combined candidate in isolation. Preview the exact target and candidate without moving either:

```sh
ws integrate --repo api --workspace-name int --target dev --plan
```

Review and test that pair. Only when authorized, run the printed command from the indicated directory. It contains both required full IDs (`--expected-target`, `--expected-head`). The plan is neither approval nor a guarantee that hooks or checkout updates will succeed.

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
