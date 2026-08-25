# Phase 4: enforce database compatibility and backfills

Status: implemented on 2026-08-21; ready for phase review before Phase 5.

## Goal

Implement forward-only expand-and-contract changes without allowing code and
database schemas to become incompatible.

## Depends on

[Phase 3](phase-3-coordinator.md) has passed its exit gate.

## In scope

- One app-scoped, monotonically increasing migration version and checksum
  ledger shared by expand and contract migrations.
- Catalog-aware semantic validation under the app database lock.
- Atomic expand bundles with lock, statement, and stage deadlines.
- Server compatibility-generation ranges and digest-bound writer capability
  evidence.
- A purpose-limited structured backfill executor with checkpoints, bounded
  batches, residual reconciliation sweeps, and completion predicates.
- Automatic contract migration gates; no user-approval pause.
- Durable contract intent, rollback-ineligibility barrier, user-database
  generation commit, and restart reconciliation.
- Database privileges and validation that prevent browser roles and frontend
  code from mutating app tables. Persistent application writes use the server
  API.
- Codex prompt and manifest validation for all database rules.

## Out of scope

- Arbitrary generated DML backfills.
- Reverse migrations or database-history rollback.
- Provider deployment reconciliation and route activation.

## Required contract gates

A contract migration runs automatically only when:

1. The backfill is complete and its reconciliation predicate returns zero.
2. The active server accepts the target database generation.
3. The active server no longer reads or writes the old representation.
4. Incompatible snapshots are rollback-ineligible.
5. The migration touches only the app's allowed database objects.

Failure of any gate rejects the deployment before contract mutation.

## Required tests

- Migration N failure rolls back the whole new bundle and ledger writes.
- Duplicate, changed, missing, and out-of-order migration history is rejected.
- Drops, renames, narrowing changes, premature constraints, and mixed
  code-plus-contract releases are rejected in the wrong phase.
- Schema expansion followed by server failure leaves the old server working.
- A backfill starts only after the exact active server capability is healthy.
- Browser-write grants, policies, frontend manifests, and client write calls are
  rejected by their applicable validation layers.
- UUID cursor backfills plus residual sweeps repair rows inserted or changed
  behind the cursor.
- Crashes before batch commit, after commit, and after checkpoint converge
  without skipped or corrupt rows.
- Contract work advances the generation without user interaction only after all
  automatic gates pass.
- Crashes around contract intent, rollback ineligibility, database commit, and
  control-plane completion reconcile from the authoritative ledger.

## Exit gate

Expansion remains compatible with the old server, backfills are crash-safe,
browser writes are prohibited, and premature contract changes cannot mutate the
database.

## Implementation notes

- Manifest version 2 is validated identically on the device and cloud. Expand,
  backfill, and contract declarations are mutually constrained, and contract
  releases must name completed backfills plus required and forbidden writer
  capabilities.
- Expand and contract directories share one immutable contiguous migration
  ledger. SQL is parsed into a narrow phase-specific allowlist, rechecked
  against the live catalog under the app advisory lock, and executed with short
  lock, statement, and whole-stage deadlines.
- Each requested phase is one PostgreSQL transaction with its ledger writes.
  Contract commits also atomically advance the authoritative user-database
  compatibility generation and write a digest-bound contract receipt.
- Built server capabilities are immutable evidence tied to the exact image
  digest. They become active only when the running release reports the same
  digest and exact capability set and accepts the database generation.
- Structured backfills use stable non-null unique UUID/integer cursors,
  allowlisted copy assignments, bounded batches, data-first checkpoints, and
  full-range residual sweeps until zero mismatches remain. The executor uses a
  non-login app backfill role with transaction-scoped column grants and rejects
  concurrent execution of the same job.
- Contract preparation, snapshot rollback ineligibility, events, and device
  outbox writes commit together. A restart reconciles the control intent from
  the authoritative user-database contract ledger. Replaying an already
  committed contract is safe.
- App schemas grant writes only to the server runtime role. The archive scanner
  also rejects direct frontend Supabase mutations; browser Supabase use remains
  limited to authentication and explicitly read-only access.
- The Codex deployment prompt now spells out expand, old-authoritative
  dual-write, structured backfill, and later database-only contract behavior.
  It does not ask for user approval before migrations.

## Exit-gate evidence

- Phase 4 safety tests cover manifest gates, incompatible expand rejection,
  scoped contract validation, global migration history, frontend-write
  rejection, digest-bound writer evidence, automatic contract gates,
  authoritative reconciliation, residual sweeps, and crash ordering: 18
  passed.
- Full `aios-cloud` suite: 117 passed.
- Connected manifest, prompt, and Codex job suite: 73 passed.
- Full `mini-aios` suite excluding the pre-existing stateful
  `tests/test_tools.py` process-session smoke script passed; the last complete
  count remains 257 passed and 16 skipped.
- Ruff passes on every Phase 4 file. Repository-wide cloud Ruff still reports
  three unrelated pre-existing findings outside this phase.
- Both SQL migrations were generated with Supabase CLI 2.72.7 and were not
  applied to a live project. PostgreSQL `db lint --local` could not run because
  this machine has no Docker binary or local Supabase database.
