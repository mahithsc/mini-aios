# Phase 3: build the cloud aggregate coordinator

Status: implemented on 2026-08-21; ready for phase review before Phase 4.

## Goal

Create one durable aggregate deployment that owns the complete app release and
prevents overlapping database or provider work for the same app.

## Depends on

[Phase 2](phase-2-local-facade.md) has passed its exit gate.

## In scope

- Aggregate deployment, composed snapshot, component attempt, dependency,
  event, lease, and notification-outbox records.
- Per-app execution serialization with a fencing generation.
- Idempotent acceptance of the same release/handoff.
- Whole-release preflight before any provider or database mutation.
- Component-flow derivation from the verified manifest, including inheritance
  of omitted existing components.
- Aggregate status reads, missing-secret resume, retry eligibility, and
  compatible rollback request validation.
- Compatibility adapters for current component/status reads.
- Legacy mutation paths acquire the aggregate app lock until cutover.

## Out of scope

- New migration and backfill execution semantics.
- Provider-specific reconciliation and public route activation.
- Main-agent tool cutover.

## Core state rules

- Only one aggregate deployment may hold an app's execution lock.
- Repeating the same accepted handoff returns the existing deployment.
- A different handoff is rejected with `deployment_in_progress` while work is
  running.
- A preflight-only missing-secret deployment releases the lock and may be
  superseded by a newer handoff.
- Resume and retry reacquire the lock only for the latest eligible generation.
- State transition, event append, dependency update, and outbox enqueue commit
  atomically.

## Required tests

- Two deployments for one app cannot execute concurrently.
- Deployments for different apps can progress independently.
- Resume/retry races cannot revive a superseded generation.
- Missing-secret resume succeeds only after the cloud verifies the binding.
- Losing a secret after mutation begins creates a failed retryable deployment,
  not `action_required`.
- Omitted components are inherited and cannot be silently removed.
- Coordinator restart reconstructs the same aggregate and component state.
- Legacy mutation tools cannot bypass the per-app lock.

## Exit gate

One app cannot run overlapping aggregate deployments, every transition is
durable, and status is recoverable after coordinator restart.

## Implementation notes

- The cloud stores aggregate deployments, base composed snapshots, immutable
  numbered component attempts, dependency edges, append-only events, fenced
  per-app leases, and device notification-outbox rows.
- PostgreSQL uses an app-scoped transaction advisory lock. The SQLite
  development mirror performs an immediate lease-row write in the same
  transaction, and upgrades existing local databases with the new columns.
- Acceptance verifies app ownership, immutable artifact identity, release
  readiness, legacy in-flight work, component inheritance, and required secret
  binding metadata before any provider or user-database mutation.
- Secret values are not read during coordination. Missing bindings create
  `action_required` only before execution and release the app lease. If a
  secret disappears after execution begins, the deployment fails as retryable
  and must pass secret preflight again before retry.
- Resume and retry accept only the latest app generation. Each reacquisition
  increments the fencing generation, so stale workers and superseded releases
  cannot complete work.
- Every implemented transition appends its event and notification-outbox row
  in the same database transaction as the state change.
- Rollback validation uses a dedicated database compatibility generation, not
  the ordinary migration sequence; database-only rollback remains rejected.
- The Phase 2 device facade now submits the artifact ID and immutable source
  commit to the aggregate endpoint and preserves safe canonical cloud error
  metadata. Legacy component mutation remains available internally for the
  Phase 6 cutover, but cannot start or resume through a held aggregate lease.
- Provider calls, migration execution, activation, and main-agent tool cutover
  remain intentionally absent for Phases 4–6.

## Exit-gate evidence

- Coordinator tests cover atomic/idempotent acceptance, restart recovery,
  same-app serialization, independent apps, stale resume and retry rejection,
  verified missing-secret resume, post-start secret loss, immutable retry
  attempts, event/outbox parity, inherited components, legacy lock interop,
  tenant isolation, and compatibility-aware rollback validation: 12 passed.
- Full `aios-cloud` suite: 99 passed.
- Connected device facade, cloud-client, and aggregate-contract suite: 56
  passed.
- Full `mini-aios` suite excluding the pre-existing stateful
  `tests/test_tools.py` process-session smoke script: 257 passed, 16 skipped.
- Ruff passes on all Phase 3 files. Repository-wide cloud Ruff still reports
  four unrelated pre-existing findings outside this phase.
- The migration was generated with the Supabase CLI and was not applied to a
  live project. PostgreSQL `db lint --local` could not run because this machine
  has no running local Supabase database or Docker binary; SQLite schema and
  query verification is covered by the tests above.
