---
name: coding-coordination
description: Coordinate software changes across coding subagents, worktrees, or repositories. Use when splitting features or fixes into parallel slices, resuming a development effort, reviewing multiple contributions, or integrating and verifying their combined result.
---

# Coding coordination

**Maximize useful parallel development.** Actively look for independent outcomes that multiple coding and frontend agents can deliver at once, even within one repository or specialty. Do not default to one worker per feature, repository or role. Keep a change together when splitting would cost more than it saves. Make a small, tightly coupled edit yourself when briefing a worker would cost more.

The coordinator owns technical decisions, review, integration and the final answer. An assigned implementer stays within its brief; it does not start another coordination tree. Prefer the simplest complete change. Avoid unrelated refactors. Capture repeatable checks in unit or integration tests with a short intent comment; explain any checks that remain manual.

## Choose the working boundary

Establish the requested result, acceptance checks, starting revisions and authority before writing. Resolve material scope, architectural and safety decisions; leave routine implementation choices to the worker. Distinguish investigation, implementation, local commits, integration and publication. Do not infer a target from the checked-out branch. If the user authorized integration into a named target, carry it through review and verification without asking at every step. That does not authorize a push, deployment or release. If asked to stop at review, preserve the candidates.

- **In a repository:** keep isolated work in that repository. For parallel changes, the coordinator owns an integration workspace. Its `NOTES.md` holds shared decisions and the slice table. Do not create a separate project just to fix a bug.
- **In a designated feature directory:** use that non-Git directory as the coordination root, even for one repository. Keep the overall goal, decisions, dependencies, per-repository targets and joint checks in `TASK.md`. Link existing documents rather than copying them. Keep project deliverables in their repositories. Register local repositories there only when development starts. Do not treat an arbitrary directory as permission to write.
- **Resuming:** use existing records and workspaces; do not nest a new effort inside a slice. Respect read-only requests, even if there is a writable task directory.

Use **git-workspace** for local worktrees, handoff records and guarded updates. Start with its compact listing; drill into individual workspaces only when needed. An incomplete listing is not evidence that missing work stopped. If the skill is unavailable, use the host's equivalent isolation and verification controls. Never substitute concurrent writes to one checkout. If isolation is unavailable, serialize writes and parallelize independent read-only work.

Check the rules, permissions and current state of each affected repository and subtree. A different working directory does not guarantee the host loaded its instructions or policies. A new worktree starts from committed code, not local edits or ignored configuration. Do not move someone else's edits, copy credentials or bypass missing permissions.

## Split by dependencies, integrate by ownership

1. Split by independently testable outcomes. Keep each implementation with its callers, wiring, tests and docs. Give shared files one owner, isolate builds, ports and test data, and separate any conflicting edits so unrelated work can still run in parallel.
2. Record a dependency only when a slice needs a specific artifact, decision or exclusive resource. Pin a shared contract once; if it changes code, land it on the appropriate integration branch before dependent work. A client that needs only the contract need not wait for the server implementation.
3. Use a branch tree for integration, not as a scheduling barrier. Give a group its own integration branch when it must be verified together before entering its parent. Branch its leaves from that group. One independent writer in a repository can hand over a single candidate directly. Each repository has its own candidate; there is no cross-repository Git merge.
4. Keep the dependency graph acyclic. If two slices require each other's implementation, extract the shared change or combine them. Start code-dependent work from the reviewed, integrated prerequisite. If stacking is necessary, pin the exact dependency commit and re-review and re-test after it changes.

## Dispatch and advance

Use the host's actual delegation capabilities, not particular tool names, roles, IDs or working-directory defaults. Select workers by available tools, permissions and relevant context. A read-only worker can investigate but cannot own a write or a required test run it cannot perform.

- Dispatch **all ready, independent slices** together up to the host's limit. If capacity is tight, prioritize work that unlocks the longest dependency chain. Fill each free slot immediately when ready work exists. Batch workspace creation for ready siblings with existing bases in one repository; never wait to form a batch.
- Give each worker the goal, acceptance, baseline, write scope, constraints, relevant paths and symbols, known pitfalls, checks and expected evidence. If an accessible `NOTES.md` covers these, send its location and only the missing information. Explicitly scope any local commit permission to the assigned branch; never imply merge or push rights. Give the worker its code and record locations, and access to both if it must update both.
- If files are not shared, send a self-contained brief and the required inputs. Require a retrievable patch or commit against a named baseline plus test evidence. A path or commit ID in an inaccessible sandbox is not a delivery. If changes cannot be transferred, keep that worker read-only.
- Process each result as soon as the host exposes it. Review it, integrate accepted work and dispatch newly unlocked slices without waiting for unrelated ones. While work runs, advance only independent work; do not preemptively repeat the assignment.
- With automatic delivery, yield when nothing else can advance. With explicit waits, wait for **any** completion that can free capacity or unlock work. With blocking calls, use native parallel batches if supported, otherwise work sequentially. Do not assume a return from the current turn will wake the coordinator on a different host. Pending required work is not a final answer.

## Resume and review

For parallel or multi-session work, keep one compact table: slice, workspace or artifact, dependencies, owner or resumable handle if available, state and revision. Distinguish dispatched, delivered, reviewed, integrated and verified. On resumption, reconcile the record with live workers, actual files and Git state before reassigning work.

Ask workers to record progress before stopping and return the commit ID or patch, checks with outcomes, and remaining gaps. Reuse useful sessions with only new evidence and instructions. If progress stalls, diagnose scope, permissions, tools or time limits before retrying. Confirm previous writers and their processes have stopped before transferring ownership. If uncertain, preserve the workspace and use separate isolation.

A worker finishing is not acceptance. Freeze writes. Use the workspace review summary to locate changes, then inspect the **actual diff against the recorded baseline, new files and working state**. Check each acceptance condition, callers, schemas, configuration, tests and docs. Look for missed failure paths, weakened assertions, unnecessary complexity and unrelated edits. Read [the review checklist](references/review-checklist.md) for risky, cross-module or uncertain changes. Resolve material gaps and verify the corrected revision; a new commit invalidates affected evidence.

## Integrate and close

- Merge accepted leaves into their owning branch in dependency order. Preserve ancestry by default; follow explicit project rules. Resolve conflicts and test the combined behavior. Integrate a verified group into its parent, bottom up. A passing set of isolated tests is not an integration test.
- For cross-repository changes, record the exact candidate tuple and exercise the shared contract end to end. Recheck affected interactions if any revision changes. Before advancing authorized targets, verify each candidate contains its expected target and both tips still match. If a target moves, absorb its changes and review and test again. Never just refresh the expected IDs.
- Use one integrator per target. Compare each integration plan's two pinned commits to the tested pair before executing it. Advance authorized targets separately in the required order. Cross-repository updates are not atomic. On partial success, report exactly which targets moved and preserve remaining candidates. Never stash, reset or overwrite unrelated work.
- Retire owned workspaces children first, once handoffs and recovery are secure and no dependent work needs them. Stop related processes and preserve records and ignored outputs worth keeping. Respect cleanup authority; on cancellation, save recoverable work before any authorized removal. Do not delete by branch prefix.
- Report the result, revisions and target state, checks actually run, gaps, remaining risks and cleanup. State what still needs a decision or action. Releasing a workspace proves nothing about acceptance.
