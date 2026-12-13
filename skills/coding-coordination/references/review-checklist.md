# Review a coding contribution

Use relevant questions, not a score. Follow the change into its callers and verify the result, not just the report.

## Delivery and scope

- Do the baseline, candidate, actual checkout, full diff, untracked files and handoff agree? Is all required work available to the integrator?
- What observable behavior proves each acceptance condition? Are changes to callers, configuration, schema, generated files and documentation consistent?
- Did the change overwrite local work, add credentials, temporary artifacts, unnecessary dependencies or unrelated edits?

## Simplicity and design

- Does the implementation follow local conventions and use one source of truth for state and decisions? Could two copies drift?
- Do components depend only on the interfaces they need? Can a repeated step or needless layer be removed without obscuring ownership or a failure boundary?
- Is the code simpler to reason about, not just shorter? Avoid unrelated refactors.

## Test evidence

- Does a regression test exercise the affected production path and distinguish the old and new behavior? Would a mock conceal the failure?
- Do deterministic outcomes have precise assertions? Were any assertions weakened or failures hidden? Does a negative test inspect residual state and resources as well as the error?
- Which checks ran against this exact revision and environment? What evidence would change the conclusion?

## Risks introduced by the change

- **State:** partial success, compensation, duplicate delivery, retries and idempotency.
- **Concurrency:** shared writes, ordering, stale callbacks, cancellation and timeouts.
- **Resources:** acquisition failure, leaks, cleanup and repeated close.
- **Access:** permissions, path traversal, links, overwrites and untrusted inputs.
- **I/O:** malformed data, size limits, subprocess failure, exit status and partial output.
- **Compatibility:** existing callers, old stored data, supported versions, platforms and migrations.

## Combined candidate

- Do independent implementations agree on the same contract? Did conflict resolution preserve both behaviors?
- Are affected builds, tests and end-to-end checks green on the combined revisions? Can the named targets still advance from the verified bases?
- What remains unverified, who can resolve it, and what should not be merged or removed yet?
