---
name: coding-coordination
description: Coordinate software changes across coding subagents, worktrees, or repositories. Use when splitting features or fixes into parallel slices, resuming a development effort, reviewing multiple contributions, or integrating and verifying their combined result.
---

# Coding coordination

Find independently testable outcomes that coding and frontend agents can deliver in parallel, even within one repository or specialty. Keep tightly coupled changes together. Make a small edit yourself when delegating costs more than it saves.

The coordinator owns technical decisions, scheduling, review, integration and the final answer. An assigned implementer stays within its brief. If a slice could benefit from further splitting, return that decision to the coordinator rather than launching another coordination effort.

## Establish the boundary

Confirm the intended behavior, acceptance checks, affected repositories, starting revisions and authority before writing. Separate investigation, implementation, local commits, internal merges, updates to named targets and publication. A checked-out branch is not permission to update it. Carry an authorized integration through verification without prompting at each step. Stop at the candidates when asked for review. A local merge does not authorize a push, deployment or release.

Use the chosen working directory as the root for the whole effort. When starting in a repository its primary checkout is the natural root. Use **git-workspace** to find existing workspaces, bind any additional approved repositories, isolate changes and verify local updates. Start with the compact listing; an incomplete result does not establish that missing work stopped. When resuming from a workspace, reconnect to its root rather than creating a new one.

Check each affected repository's rules, permissions and working state. Changing directories does not guarantee the host loaded the right policies. New worktrees start from committed code, not local edits or ignored configuration. Do not move someone else's edits, copy credentials or bypass missing permissions. If the skill is unavailable, use equivalent host controls. Without isolation, serialize writes and parallelize only independent reads.

## Plan dependencies and integration separately

**When can the work start?** Record a dependency only for a required artifact, decision or exclusive resource. Agree on shared contracts early. A client that only needs a contract need not wait for the server implementation. If a prerequisite changes code, start dependent work from its reviewed, integrated revision. When stacking is necessary, pin the prerequisite commit and re-review and re-test after it changes. Break cycles by extracting shared work or combining slices.

**Where should the result land?** Build a branch tree per repository. A single writer can deliver a candidate directly. Any workspace can receive contributions: branch children from its actual branch and merge accepted changes back to it. Add an intermediate workspace only when a group needs joint verification before it enters the parent. For example, if CSV encoding and escaping must pass a round-trip test together, combine them in the export workspace before integrating export into orders. An independent query change can go straight to orders.

If a slice grows, pause its writer, reconcile outstanding edits, and establish a committed baseline under the granted authority. Reuse the workspace as the parent without moving or renaming it. Keep one owner per shared file and one writer per checkout. Isolate builds, ports and test data. Each slice includes its callers, wiring, relevant tests and docs; avoid unrelated refactors.

## Keep decisions next to the work

- Keep the design, decisions and acceptance criteria in the parent workspace's handoff notes (with **git-workspace**, its `NOTES.md`) or documents beside it. Link existing material instead of copying it. Each child needs its own scope and the relevant shared context, not the entire coordination history.
- For parallel or multi-session work keep a compact record of slice, workspace or artifact, dependencies, owner or resumable handle, state and revision. Distinguish dispatched, delivered, reviewed, integrated and verified. The coordinator updates the handoff's Progress and Delivery sections for workspaces it owns, including combined checks and remaining gaps.
- Across repositories, link the separate candidates from a shared document at the root. Reuse an existing brief where appropriate. Keep local coordination notes where they do not dirty tracked checkouts, following **git-workspace**'s storage rules when using it. Record the exact revisions, targets, joint checks and outcomes outside the workspaces being retired. Deliver project files in their own repositories.

## Dispatch and advance

Select workers by their tools, permissions and useful context, not fixed role names. A read-only investigator cannot own a write or a required test run it cannot perform.

- Dispatch **all ready independent slices** together up to capacity. Prioritize the longest dependency chain when slots are scarce. Batch workspace creation for ready siblings with existing bases in one repository; never wait to form a batch.
- Give each worker the outcome, acceptance, baseline, write scope, constraints, starting points, known pitfalls, checks and evidence expected. If accessible notes cover these, send their location and only the missing information. Specify the checkout and record paths and allow access to both if needed. Limit any commit permission to the assigned branch; never imply merge or push rights.
- Without shared files, supply a self-contained brief and inputs. Require a retrievable patch or commit against a named baseline plus test evidence. An inaccessible sandbox path or commit ID is not delivery. Keep workers read-only if changes cannot be transferred.
- Process each delivery as soon as the host exposes it. Review, integrate accepted work and fill free slots as soon as dependencies allow. Advance only independent work while others run; do not repeat a live assignment.
- With automatic result delivery, yield when nothing else can advance. With explicit waits, wait for any useful completion. With blocking calls, use native parallel batches if supported, otherwise proceed sequentially. Do not assume ending a turn will resume work on another host.

## Resume and review

Reconcile the records with live workers, actual files, commits and upstream relationships before reassigning work. Ask workers for progress before stopping, the commit or patch, checks actually run and remaining gaps. Reuse useful sessions with new evidence and instructions. Diagnose scope, permissions, tools and time limits before retrying. Confirm writers and their processes have stopped before transferring ownership. If uncertain, preserve the workspace and use separate isolation.

Delivery is not acceptance. Freeze writes. Use the workspace review summary to locate changes, then inspect the **actual diff against the recorded baseline, new files and working state**. Check each acceptance condition, failure path, caller, schema, configuration, test and document affected. Look for weakened assertions, unnecessary complexity and unrelated edits. Prefer focused repeatable tests with a short intent comment; explain checks that remain manual. Resolve material gaps and verify the corrected revision.

- For risky, cross-module or uncertain changes, read [the review checklist](references/review-checklist.md) before accepting the contribution.

## Integrate and close

1. Advance owning branches with reviewed changes in dependency order, preserving ancestry unless project rules say otherwise. When an owning or target branch has moved ahead, merge it into the candidate, resolve conflicts and verify combined behavior there before advancing the target. Isolated passing tests do not establish integration.
2. Exercise cross-repository contracts end to end against the recorded candidates. If a candidate or target changes, incorporate the new state and repeat affected reviews and checks. Never simply refresh expected commit IDs.
3. Use one integrator per target. Check the authorized target is contained in the candidate and both planned tips match the tested pair. Advance each authorized target separately in the required order. Cross-repository updates are not atomic: report partial success precisely and preserve remaining candidates. Never stash, reset or overwrite unrelated work.
4. Retire authorized, owned workspaces children first once no dependents need them. Stop processes and preserve handoffs, recovery points and useful ignored outputs. On cancellation secure recoverable work before removal. Never delete by branch prefix.
5. Report results, revisions, target state, actual checks, gaps, remaining risks, cleanup and any decision still needed. Releasing a workspace proves nothing about acceptance.
