# JSON automation contract

Read this reference when calling `git-workspace-cli` with `--json` or consuming its structured output programmatically.

Append `--json` after a subcommand. Each invocation emits one JSON object on stdout with `command` and `ok`.

- Exit status: `0` success (`ok: true`), `1` usable results with omissions, problems or diff findings (`ok: false`), `2` invalid input or failure (`ok: false`, `error`).
- Shell bootstrap failures (for example missing `uv`) and `--help` output are plain text.
- A non-zero exit is not proof that a write was rolled back; inspect reported state before retrying.

## Command payloads

- **`init`**: returns `root` and the effective `repos` mapping, including any implicit primary-checkout binding. On workspace results `repo` is a repository name, not a path.
- **`list` / `status`**:
  - `list` returns `workspaces` and `errors`; consume both together. Run `list` from the root to inspect all bound repositories and catch unregistered `.workspace/` directories; inside a managed checkout in a multi-repository root, `list` is limited to that checkout's repository.
  - `status` returns one `workspace` object with the same fields as each `list` entry: `repo`, `name`, `branch`, `head`, `base`, `upstream`, `upstream_ref`, `upstream_configured`, `ahead`, `behind`, `dirty`, `worktree`, `notes`, `worktree_state`, `problems`.
  - `head` is the branch tip; `base` is the starting commit recorded directly in local config (`branch.<branch>.workspaceBase`). `ahead` and `behind` compare `head` to the current upstream.
  - Tracking follows Git's effective configuration, including `include.path`. If `upstream_configured` is `true` while `upstream_ref` is `null`, tracking could not be resolved. Unavailable facts are `null`; inspect `problems` before acting.
- **`create`**:
  - Single workspace returns `repo`, `name`, `branch`, `base`, `worktree` and `notes`.
  - `create --batch FILE` takes one UTF-8 JSON array per repository (`-` reads stdin). Each item requires `name`, `base_ref`, `goal` and a nonempty `acceptance` array; `boundary` and `context` are optional arrays. All array entries must be nonblank UTF-8 strings. The CLI validates the full input before creating any workspace.
  - Batch returns `created`, `failed` and `not_attempted`. On a runtime failure (exit `1`), inspect all three fields; the batch is not a transaction.
- **`review`**: returns `repo`, `repository`, `name`, `branch`, `worktree`, `notes`, `base`, `head`, `upstream`, `committed`, `staged`, `unstaged`, `checks` and `untracked`.
  - `committed`, `staged` and `unstaged` each contain `files` and `diff_command`; `committed` also includes `commits`.
  - Inspect `checks` for diff diagnostics and `untracked` for paths to read separately. Only the committed range (`base..head`) is pinned; index and working-tree evidence assumes the writer has stopped.
- **`integrate`**:
  - `--plan` returns `plan: true`, `repo`, `name`, `branch`, `target`, `expected_target`, `expected_head`, `cwd` and `argv`.
  - Applied fast-forward returns `plan: false`, `repo`, `name`, `target`, `previous_target` and `head`.
- **`release`**:
  - Unconfirmed plan returns `plan: true`, `repo`, `name`, `branch`, `head`, `merged_into`, `target_commit`, `archive_parent`, `remove`, `discarded_ignored_paths`, `entries`, `files`, `bytes`, `cwd` and `argv`.
  - Confirmed release returns `plan: false`, `repo`, `name`, `archive`, `branch`, `deleted` and `merged_into`. Verified records and `archive.json` are written to `.workspace/.archives/<stamp>-<name>/`.

For `integrate --plan` and unconfirmed `release`, pass the returned `cwd` and `argv` directly as structured process arguments, not shell input. Inspect the plan before any authorized replay; the integration plan must match the tested target and head, and release confirmation binds the root, repository, branch, checkout, current inventory and recovery target.
