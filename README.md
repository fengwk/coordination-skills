# Coordination Skills

Coordinate coding subagents without tying your workflow to one agent runtime. Split a change into independently testable pieces, start work as dependencies clear, and verify the combined result before updating local branches.

[简体中文](README.zh-CN.md)

| Skill | What it does |
| --- | --- |
| [coding-coordination](skills/coding-coordination/SKILL.md) | Guides the coordinator through scope, parallel dispatch, review, verification, integration and handoff. |
| [git-workspace](skills/git-workspace/SKILL.md) | Provides a local CLI for isolated Git worktrees, handoff records, guarded fast-forwards and verified archives. |

## Install

From the **destination project**, give the [skills CLI](https://github.com/vercel-labs/skills) the path to this checkout:

```sh
npx skills add /path/to/coordination-skills --list
npx skills add /path/to/coordination-skills --skill coding-coordination git-workspace
```

Select the target agent(s) when prompted. The default scope is the current project. Use `-g` for a user-wide installation. Check for same-named skills first: installation can replace an existing `git-workspace`. For a hosted copy, replace the path with its `owner/coordination-skills` GitHub shorthand or Git URL. No npm package for this repository is needed.

If your host doesn't support this installer, load the relevant `SKILL.md` as instructions and keep each skill's companion files alongside it. The Git helper needs a POSIX shell, Python 3.8+ and Git. See [CLI requirements and tests](skills/git-workspace/scripts/README.md).

## Try it

**Inside a repository**

> Use coding-coordination to implement date filtering and CSV export. Start from `dev`. Keep work isolated, test the boundary cases, and give me the combined candidate to review. Do not update `dev` or push.

**Inside a separate non-Git feature directory**

> Use this directory for the orders feature. The API is at `/src/orders-api` on `dev` and the client at `/src/orders-web` on `main`. Use git-workspace for isolation. Agree on the filter contract, parallelize independent changes and verify both candidates together. Stop before integration into the target branches.

The coordinator keeps shared decisions and dependencies in one place. In a feature directory, the result can look like this:

```text
orders/
├── TASK.md                       # decisions, owners, revisions and joint checks
├── .git-workspace.json           # local repository paths, not live status
├── work/
│   ├── api/
│   │   ├── int/                  # integration candidate
│   │   ├── query/
│   │   └── export/
│   │       ├── NOTES.md          # slice brief and evidence
│   │       └── worktree/         # linked Git checkout
│   └── web/ui/
└── archives/                     # verified records, not code backups
```

The **dependency graph** determines what can start. The **branch tree** determines where reviewed changes merge. For example, when the API contract is fixed the UI can start while backend work continues. Export can start once the query change it needs has been reviewed and integrated, even if the UI is still running. Test the exact pair of final revisions. Updating two repositories is never atomic.

## Host capabilities and boundaries

The coordinator uses the host's own delegation and result mechanisms. No fixed role names, background jobs, shared working directory or session handles are required. A host that exposes individual results can unlock work immediately. A blocking host is limited to its own parallel batches or sequential calls. Without shared storage, use transferable patches and test evidence. Without safe isolation, serialize writes.

These instructions do not add subagents, permissions or a scheduler. Only use trusted repositories and feature directories. Worktrees share Git metadata, not uncommitted changes or automatically loaded project policy. Check each project's rules and approvals before work. Local integration is separate from publication; the helper does not push or deploy.
