# Maintaining git-workspace-cli

`git-workspace-cli` is the entry point. Its `/bin/sh` launcher requires [uv](https://docs.astral.sh/uv/) and runs `git_workspace.py` with `uv run --quiet --no-config --script`. uv supplies Python 3.8+ (the PEP 723 header) from its own or the system installations and caches the script environment outside the caller's project. `--no-config` keeps the caller's uv settings and `.python-version` out, and the launcher clears `PYTHONPATH`. `--help` works without a repository or Git. Operations require Git 2.36+ (`git worktree list -z`).

Keep the runtime and tests standard-library only. Never install packages into the caller's environment or update project lockfiles. If a feature genuinely needs a third-party library, declare it in the PEP 723 header; uv installs it into the script's own cached environment.

## Root and ownership

A root is a primary checkout or a trusted directory outside Git. Run `git-workspace-cli init --repo /src/orders-api --repo web=/src/storefront` there to register primary checkouts. Each path defaults to its basename as the selector. The root's own repository is implicit. Registration merges additional bindings under a lock, then atomically replaces `.workspace/config.json` with the explicit `repos` mapping. Example:

```json
{"repos":{"orders-api":"/src/orders-api","web":"/src/storefront"}}
```

Before creation, all bound repositories must be accessible to rule out stale registrations for the requested paths. Under a short root-wide lock the CLI rechecks case-insensitive uniqueness and reserves `.workspace/<name>/`. It releases that lock before Git creates `worktree/<name>`, so unrelated repositories can check out files concurrently. Use `worktree/` for the linked checkout and its siblings for records. The name must be available in the root and the branch in the chosen repository. The directory never encodes the integration tree. Git's worktree registration identifies the repository; a branch's local upstream identifies its parent. `branch.<branch>.workspaceBase` preserves the initial commit independently of both. Neither branch-name prefixes nor the text in `NOTES.md` authorize operations.

`list` reads each repository's worktree registrations and reports upstream relationships within this root. Use `--repo NAME` to filter, or to choose a repository for `create` when multiple are bound. From a managed checkout the CLI identifies its root and repository. A missing binding or `.git` file must not redirect it to another checkout. A workspace missing its registered checkout is not safe to release.

## Automation contract

Append `--json` after a subcommand. Each invocation emits a single object on stdout with `command` and `ok`. Use the exit status: `0` success, `1` usable results with omissions or check findings, `2` invalid input or failure (`error`). The shell bootstrap and `--help` are plain text. A failure is not proof that a write was rolled back.

- `init` returns `root` and the effective `repos` mapping, including any implicit binding. On workspace results `repo` is a repository name, not a path.
- `list`: consume `workspaces` and `errors` together. `status` returns one `workspace` with the same fields. `head` and `base` are the branch tip and recorded starting commit; `ahead` and `behind` compare the tip to the current upstream. Unavailable facts are `null`; inspect `problems` before acting.
- `create` returns `repo`, `name`, `branch`, `base`, `worktree` and `notes`. For `create --batch FILE`, pass one UTF-8 JSON array per repository (`-` for stdin). Each item requires `name`, `base_ref`, `goal` and a nonempty `acceptance` array. `boundary` and `context` are optional arrays. All array entries are nonblank strings. The CLI validates the whole input before creating workspaces. On a runtime failure, inspect `created`, `failed` and `not_attempted`; the batch is not a transaction.
- `review`: `committed`, `staged` and `unstaged` each have `files` and a `diff_command`. Check `checks` for diagnostics and `untracked` for paths to inspect separately. Only the committed range is pinned. Index and working-tree evidence assumes the writer has stopped.
- `integrate --plan` and unconfirmed `release`: use the returned `cwd` and `argv` as data, not shell input. Inspect the plan before any authorized replay. The integration plan must match the tested target and head. Release confirmation binds the root, repository, branch, checkout, current inventory and recovery target. Verified records and `archive.json` go to `.workspace/.archives/<stamp>-<name>/`.

## Testing

Run from the repository root:

```sh
skills/git-workspace/scripts/git-workspace-cli --help
python3 -B -m unittest discover -s skills/git-workspace/scripts/tests -v
```

To check the minimum version, run the suite with a Python 3.8 interpreter and set `UV_PYTHON` to its path. The tests use disposable local repositories. They exercise the launcher, repository selection, shared names, nested upstreams, stale candidates, worktree ownership, locking, ignored files, confirmation, recovery and archive failure paths. No remote, model, account or agent runtime is required.

Keep root discovery and repository selection separate from Git operations. Test a standalone copy too: the launcher must remain executable with its implementation next to it, including under paths containing spaces.
