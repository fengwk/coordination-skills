# Maintaining git-workspace-cli

`git-workspace-cli` is the entry point. Its `/bin/sh` launcher requires [uv](https://docs.astral.sh/uv/) and runs `git_workspace.py` with `uv run --quiet --no-config --script`. uv supplies Python 3.8+ (the PEP 723 header) from its own or the system installations and caches the script environment outside the caller's project. `--no-config` keeps the caller's uv settings and `.python-version` out, and the launcher clears `PYTHONPATH`. `--help` works without a repository or Git. Operations require Git 2.36+ (`git worktree list -z`).

Keep the runtime and tests standard-library only. Never install packages into the caller's environment or update project lockfiles. If a feature genuinely needs a third-party library, declare it in the PEP 723 header; uv installs it into the script's own cached environment.

## Automation contract

Append `--json` after a subcommand. Each invocation emits a single object on stdout with `command` and `ok`. Use the exit status: `0` success, `1` usable results with omissions or check findings, `2` invalid input or failure (`error`). The shell bootstrap and `--help` are plain text. A failure is not proof that a write was rolled back.

- `init` returns `id`, `task_root` and the `repos` mapping. On workspace results, `repo` is the selected alias or `null` in repository mode, not a path.
- `list`: consume `workspaces` and `errors` together. `status` returns one `workspace` with the same fields. `head` and `base` are the branch tip and recorded starting commit; `ahead` and `behind` compare the tip to the current upstream. Unavailable facts are `null`; inspect `problems` before acting.
- `create` returns `repo`, `name`, `branch`, `base`, `worktree` and `notes`. For `create --batch FILE`, pass one UTF-8 JSON array per repository (`-` for stdin). Each item requires `name`, `base_ref`, `goal` and a nonempty `acceptance` array. `boundary` and `context` are optional arrays. All array entries are nonblank strings. The CLI validates the whole input before creating workspaces. On a runtime failure, inspect `created`, `failed` and `not_attempted`; the batch is not a transaction.
- `review`: `committed`, `staged` and `unstaged` each have `files` and a `diff_command`. Check `checks` for diagnostics and `untracked` for paths to inspect separately. Only the committed range is pinned. Index and working-tree evidence assumes the writer has stopped.
- `integrate --plan` and unconfirmed `release`: use the returned `cwd` and `argv` as data, not shell input. Inspect the plan before any authorized replay. The integration plan must match the tested target and head. Release confirmation binds the current archive inventory and recovery target.

## Testing

Run from the repository root:

```sh
skills/git-workspace/scripts/git-workspace-cli --help
python3 -B -m unittest discover -s skills/git-workspace/scripts/tests -v
```

To check the minimum version, run the suite with a Python 3.8 interpreter and set `UV_PYTHON` to its path. The tests use disposable local repositories. They exercise the shell launcher, repository and external layouts, the upstream tree, stale candidates, worktree ownership, locking, ignored files, confirmation, recovery and archive failure paths. No remote, model, account or agent runtime is required.

When editing the CLI, keep layout selection separate from Git operations. Both layouts must enforce the same checks before modifying a target or removing a workspace. Run the installed copy too: the launcher needs to remain executable with its implementation next to it, including under paths containing spaces.
