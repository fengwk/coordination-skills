# Maintaining git-workspace-cli

`git-workspace-cli` is the entry point. Its `/bin/sh` launcher checks `python3` (3.8 or newer, for `shlex.join`) and invokes `git_workspace.py` in isolated mode. The implementation uses only the Python standard library. The project directory and `PYTHONPATH` must not be able to replace the CLI's imports. `--help` works without a repository or Git. Operations require Git on `PATH` with support for linked worktrees, NUL-delimited porcelain listings and transactional `update-ref`.

Run from the repository root:

```sh
skills/git-workspace/scripts/git-workspace-cli --help
python3 -B -m unittest discover -s skills/git-workspace/scripts/tests -v
```

The tests use disposable local repositories. They exercise the shell launcher, repository and external layouts, the upstream tree, stale candidates, worktree ownership, locking, ignored files, confirmation, recovery and archive failure paths. No remote, model, account or agent runtime is required.

When editing the CLI, keep layout selection separate from Git operations. Both layouts must enforce the same checks before modifying a target or removing a workspace. Run the installed copy too: the launcher needs to remain executable with its implementation next to it, including under paths containing spaces.
