# Maintaining git-workspace-cli

`git-workspace-cli` is the entry point. Its `/bin/sh` launcher requires [uv](https://docs.astral.sh/uv/) and runs `git_workspace.py` with `uv run --quiet --no-config --script`. uv supplies Python 3.8+ (the PEP 723 header) from its own or the system installations and caches the script environment outside the caller's project. `--no-config` keeps the caller's uv settings and `.python-version` out, and the launcher clears `PYTHONPATH`. `--help` works without a repository or Git. Operations require Git 2.36+ (`git worktree list -z`).

Keep the runtime and tests standard-library only. Never install packages into the caller's environment or update project lockfiles. If a feature genuinely needs a third-party library, declare it in the PEP 723 header; uv installs it into the script's own cached environment.

## Root and ownership

A root is a primary checkout or a trusted directory outside Git. Run `git-workspace-cli init --repo /src/orders-api --repo web=/src/storefront` there to register primary checkouts. Each path defaults to its basename as the selector. The root's own repository is implicit. Registration merges additional bindings under a lock, then atomically replaces `.workspace/config.json` with the explicit `repos` mapping. Example:

```json
{"repos":{"orders-api":"/src/orders-api","web":"/src/storefront"}}
```

Before creation, all bound repositories must be accessible to rule out stale registrations for the requested paths. Under a short root-wide lock the CLI rechecks case-insensitive uniqueness and reserves `.workspace/<name>/`. It releases that lock before Git creates `worktree/<name>`, so unrelated repositories can check out files concurrently. Use `worktree/` for the linked checkout and its siblings for records. The name must be available in the root and the branch in the chosen repository. The directory never encodes the integration tree. Git's worktree registration identifies the repository; a branch's local upstream identifies its parent. `branch.<branch>.workspaceBase` preserves the initial commit independently of both. Neither branch-name prefixes nor the text in `NOTES.md` authorize operations.

`list` at the root reads each repository's worktree registrations and reports upstream relationships within this root. Use `--repo NAME` to filter, or to choose a repository for `create` when multiple are bound. In a multi-repository root, automatic selection requires exactly one registration for the workspace path across all bound repositories, even from a managed checkout. A missing binding or `.git` file must not redirect the CLI to another checkout. A workspace missing its registered checkout is not safe to release.

## Testing

Run from the repository root:

```sh
skills/git-workspace/scripts/git-workspace-cli --help
python3 -B -m unittest discover -s skills/git-workspace/scripts/tests -v
```

To check the minimum version, run the suite with a Python 3.8 interpreter and set `UV_PYTHON` to its path. The tests use disposable local repositories. They exercise the launcher, repository selection, shared names, nested upstreams, stale candidates, worktree ownership, locking, ignored files, confirmation, recovery and archive failure paths. No remote, model, account or agent runtime is required.

Keep root discovery and repository selection separate from Git operations. Test a standalone copy too: the launcher must remain executable with its implementation next to it, including under paths containing spaces.
