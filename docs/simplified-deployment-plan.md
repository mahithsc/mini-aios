# Final Simplified AIOS Deployment Plan

## Objective

Expose one durable app-deployment operation to the main agent while keeping the
existing artifact, component, provider, event, lease, route, and migration
machinery internal to AIOS Cloud.

The simplification is an API facade, not a replacement of the internal safety
state required to operate deployments reliably.

## Product decisions

The first implementation makes these explicit choices:

1. The main agent calls one deployment tool and polls one aggregate deployment.
2. AIOS supports one live deployment target per app. There is no environment
   parameter in the first version.
3. Only one aggregate deployment may execute provider or database work for an
   app at a time. A preflight-only `action_required` deployment releases the
   execution lock and may be superseded by a newer handoff.
4. DigitalOcean backends are updated in place. AIOS does not promise an atomic
   backend traffic switch or zero downtime. DigitalOcean controls the backend
   rollout, and a brief service interruption is possible.
5. Database migrations are forward-only and must use expand-and-contract
   compatibility. Database rollback means a new corrective migration, not
   reversal of migration history.
6. Data backfills are controlled, resumable cloud jobs that run only after all
   active writers of the affected data advertise the required compatibility
   capability.
7. Frontend releases remain immutable Vercel deployments. AIOS activates or
   advances the stable public route for frontend-only, server-only, and
   full-stack apps after their required public components are healthy.
8. Provider IDs, component deployment IDs, route IDs, worktree paths, and event
   cursors remain internal unless an operator diagnostic explicitly needs them.
9. Cancellation is deferred from this plan.
10. Artifact, image, deployment, and provider-resource retention and garbage
    collection are deferred from this plan.

## Availability and compatibility contract

Because the backend is deployed in place, a full-stack deployment is a rolling
transition rather than one atomic transaction. During a deployment, adjacent
versions must be able to coexist:

- The expanded database schema must continue to support the currently live
  backend.
- The old backend must work with both the old and expanded schema.
- The new backend runs against the expanded schema and supports both old and
  new data representations during the transition.
- The new backend must remain compatible with the currently live frontend.
- The new frontend is promoted only after the new backend is healthy.
- Browser/frontend code never writes app tables directly. Persistent mutations
  go through the server API, so the server is the sole application-data writer.
- Contract migrations that remove old schema are database-only deployments.
  They advance a logical database compatibility generation and make older,
  incompatible app snapshots ineligible for rollback.

The deployment is reported `active` only after every requested stage completes
and the canonical app verification passes. However, an in-place backend may
begin receiving traffic before the aggregate deployment becomes `active`. The
status response must disclose any live effects already applied.

## Agent-facing workflow

```text
Codex creates a committed workspace handoff
        ↓
deploy_app(handoff_id)
        ↓
get_app_deployment(deployment_id)
        ↓
resume_app_deployment(deployment_id)  # only when action is required
        ↓
retry_app_deployment(deployment_id)   # only after a retryable terminal failure
```

The main agent does not sequence components or carry internal IDs between
tools.

### Tool contracts

```python
deploy_app(handoff_id: str) -> (
    {
        "ok": True,
        "deployment_id": str,
        "status": (
            "queued | running | action_required | active | failed | superseded"
        ),
    }
    | {
        "ok": False,
        "status": "rejected | error",
        "error_code": str,
        "error_message": str,
        "retryable": bool,
        "deployment_id": str | None,
        "failing_stage": str | None,
        "diagnostic_id": str | None,
    }
)
```

Repeated calls with the same accepted handoff return the same aggregate
deployment. They do not upload another release or start another provider
operation.

```python
get_app_deployment(deployment_id: str) -> {
    "ok": True,
    "app_id": str,
    "release_id": str,
    "source_commit": str,
    "status": (
        "queued | running | action_required | active | failed | superseded"
    ),
    "stage": (
        "artifact | preflight | route | database_expand | database_contract | "
        "server_build | server_deploy | backfill | frontend | verification | "
        "activation"
    ),
    "components": {
        "database": "absent | inherited | pending | running | completed | failed",
        "server": "absent | inherited | pending | running | completed | failed",
        "frontend": "absent | inherited | pending | running | completed | failed",
    },
    "canonical_url": str | None,
    "live": bool,
    "effect_state": "unchanged | partially_effective | requested_release_effective",
    "live_effects": list[str],
    "required_action": dict | None,
    "progress_message": str | None,
    "attempt": int,
    "next_retry_at": str | None,
    "recent_events": list[dict],
    "error_code": str | None,
    "error_message": str | None,
    "retryable": bool,
    "diagnostic_id": str | None,
    "created_at": str,
    "updated_at": str,
}
```

`live` means that the app's canonical route is currently available; it does
not mean that this candidate release is fully serving. Only `status=active`
means the requested composed release completed successfully. Apps with no
public route have `live=false`; database-only work on an existing public app
may still report its inherited canonical route as live.

`live_effects` reports changes that may already affect the live app even when
the aggregate deployment later fails. Examples include
`database_schema_expanded`, `backend_rollout_started`, and `backend_updated`.
`required_action` is reserved for missing user-supplied secret bindings. It
identifies the missing binding and remediation without containing secret
values.

```python
resume_app_deployment(deployment_id: str) -> {
    "ok": True,
    "deployment_id": str,
    "status": "queued | running",
}
```

Resume is used after the user supplies a missing secret. It succeeds only when
the cloud verifies that the binding now exists. It is not a retry of failed
provider work. Contract migrations do not pause for user approval; they proceed
only when every machine-enforced compatibility gate passes.

```python
retry_app_deployment(deployment_id: str) -> {
    "ok": True,
    "deployment_id": str,
    "status": "queued | running",
}
```

Retry adds a numbered attempt to the same aggregate deployment. It reuses
verified completed outputs and reconciles ambiguous provider outcomes before
issuing another mutation.

```python
rollback_app_deployment(deployment_id: str) -> {
    "ok": True,
    "deployment_id": str,
    "status": "queued",
}
```

The input identifies the deployment whose live effects should be undone. Each
deployment captures its base composed app snapshot when it is accepted. A
rollback creates a new aggregate deployment from that base snapshot: exact
server image digest, frontend artifact, public-route version, and database
compatibility generation. This also handles a failed aggregate whose backend
updated before its frontend failed. Rollback never reverses database migrations
and is rejected when the base snapshot is no longer compatible. Database-only
deployments return `rollback_not_supported` unless a reviewed corrective
migration is supplied.

Every public tool uses the same canonical discriminated success/error envelope
shown on `deploy_app`; errors include optional `deployment_id` and
`failing_stage`. Invalid state transitions return a safe `error_code`, message,
retryability, and the existing deployment ID when one is relevant. Important
conflict codes include
`deployment_in_progress`, `deployment_superseded`, `invalid_resume_state`,
`invalid_retry_state`, and `rollback_not_supported`.

## Device-side handoff and artifact flow

`deploy_app` is a local facade because the handoff exists on the paired device.
The device performs only artifact finalization and submission:

1. Authenticate the paired device and verify that the handoff belongs to the
   same owner and app.
2. Create or recover a durable local operation keyed by the handoff identity,
   app, source commit/tree, and live target.
3. Claim the handoff exactly once and seal an archive from the committed Git
   objects, not mutable worktree bytes.
4. Validate the manifest, component paths, artifact limits, symlinks, forbidden
   files, and secret patterns.
5. Register the expected artifact digest, size, manifest digest, and app with
   AIOS Cloud.
6. Upload with conditional create semantics. The cloud recomputes and verifies
   the uploaded bytes and parses the manifest from the archive before marking
   the release ready.
7. Persist the handoff-to-release receipt before deleting the disposable local
   worktree.
8. Remove the disposable worktree and record the cleanup result locally.
9. Submit the release to the cloud using a stable idempotency key.
10. Persist the returned aggregate deployment ID and return it to the caller.

Every boundary is replay-safe. If the device crashes or loses a response, a
later call recovers the existing artifact or deployment rather than creating a
duplicate. A permanent source rejection requires a new Codex handoff. A
transport, provider, worker, or control-plane failure does not require a new
commit.

After submission, the device does not orchestrate individual components.

## Cloud deployment flow

```mermaid
flowchart TD
    A["Verified immutable release"] --> B["Acquire per-app deployment lock"]
    B --> C["Whole-release preflight"]
    C --> D{"Public component declared?"}
    D -- Yes --> E["Ensure stable app route exists"]
    D -- No --> F{"Database expansion declared?"}
    E --> F
    F -- Yes --> G["Apply backward-compatible schema expansion"]
    F -- No --> H{"Server declared?"}
    G --> H
    H -- Yes --> I["Build immutable image by digest"]
    I --> J["Update DigitalOcean backend in place"]
    J --> K["Wait for backend health and release identity"]
    H -- No --> L{"Backfill declared?"}
    K --> L
    L -- Yes --> M{"Required writer capability active?"}
    M -- No --> X["Require an earlier compatible writer deployment"]
    M -- Yes --> Y["Run checkpointed data backfill"]
    L -- No --> N{"Frontend declared?"}
    Y --> N
    N -- Yes --> O["Build and deploy immutable Vercel candidate"]
    N -- No --> P["Verify composed requested release"]
    O --> P
    P --> Q{"Does the composed release need a public URL update?"}
    Q -- Yes --> R["Update the stable app URL only if its route version is unchanged"]
    R --> S["Verify canonical hostname, API, and release"]
    Q -- No --> U["Verify database-only completion"]
    S --> T["Mark aggregate deployment active"]
    U --> T
```

The stages are deliberately serial in the first version. This makes live
effects, recovery, and compatibility boundaries easier to reason about.

### Whole-release preflight

No provider mutation begins until preflight validates every declared
component:

- The artifact is ready, owner-scoped, immutable, and matches the app.
- The manifest is supported and declares a valid component composition.
- For an existing app, an omitted component is inherited from the active
  composed snapshot. Component removal is unsupported in the first version
  unless a future explicit, confirmed removal operation is introduced.
- Required secrets exist and are bound to the correct app and target.
- Build files, lockfiles, Dockerfile policy, and frontend configuration are
  valid.
- Required route and public configuration can be resolved.
- Provider and tenant admission quotas permit the deployment.
- Database migrations satisfy the expand-and-contract policy.
- Declared backfills use the controlled backfill contract.
- A rollback target, when requested, is compatible with the current database
  schema.

Missing user-supplied secrets move the aggregate deployment to
`action_required`. Invalid source or failed compatibility gates end the
deployment with a non-retryable source error.

`action_required` is allowed only while preflight proves that no database or
provider mutation has started. It releases the per-app execution lock. A newer
handoff may atomically mark that paused deployment `superseded`; a superseded
deployment cannot be resumed. Resume and retry atomically reacquire the lock
and succeed only when the deployment is still the latest eligible generation.

Contract migrations follow a separate database-only branch:

```text
preflight contract change
→ revalidate active writers and the live catalog under the database lock
→ persist contract intent and mark incompatible snapshots rollback-ineligible
→ apply the contract bundle atomically
→ advance the database compatibility generation
→ verify database completion
```

A release containing contract migrations may not also deploy server or
frontend code.

## Database migration and backfill rules

### Manifest version 2 change set

Manifest version 2 separates expand migrations, controlled backfills, and
contract migrations. Version 1 remains readable for existing deployments but
cannot request backfills or contract operations.

```yaml
version: 2
app_id: app_example

database:
  target_compatibility_generation: 3
  expand_migrations: database/migrations/expand
  backfills:
    - id: copy_name_to_full_name_v1
      table: users
      cursor:
        column: id
        type: uuid
      assignments:
        full_name:
          copy_from: name
      reconcile:
        authoritative_column: name
        target_column: full_name
        condition: differs
      required_writer_capability: dual_write_name_full_name_v1
      batch_size: 500
  contract_migrations: null

server:
  database_compatibility:
    min_generation: 3
    max_generation: 4
  writer_capabilities:
    - dual_write_name_full_name_v1
```

The later removal is a separate database-only release and states its automatic
gates explicitly:

```yaml
version: 2
app_id: app_example

database:
  target_compatibility_generation: 4
  contract_migrations: database/migrations/contract
  contract_requirements:
    completed_backfills:
      - copy_name_to_full_name_v1
    required_writer_capabilities:
      - full_name_authoritative_v1
    forbidden_writer_capabilities:
      - dual_write_name_full_name_v1
```

These fields are enforced against completed durable jobs and the exact active
server image. They are not a request for user approval and they are not trusted
as self-attestation by themselves.

Frontends cannot declare database writer capabilities. Deployment requires the
current database generation to fall within the selected server's range. A
contract changing generation 3 to 4 requires the active server and every
snapshot that will remain rollback-eligible to accept generation 4.

Backfill definitions are
canonicalized and checksummed as part of the immutable release. They use only
allowlisted structured assignments and predicates; generated arbitrary DML is
not accepted. A release may contain expand work and normal components, or a
database-only contract bundle, but never both expand and contract work.

Expand and contract migration files share one global, monotonically increasing
per-app version namespace and immutable checksum ledger. Release artifacts
contain the complete known migration history; previously applied versions must
match the ledger exactly, and every new version must continue from the current
global version without gaps. Separate directories classify operations but do
not create separate numbering sequences.

### Expand migrations

An ordinary deployment may make only changes that remain compatible with the
currently live backend. Allowed examples include:

- Add a nullable column.
- Add a column with a safe default.
- Add a new table without changing existing tables.
- Add a non-breaking index.
- Add a constraint in a non-enforcing or separately validated form where the
  database supports it.

The same release may not:

- Drop or rename a table or column.
- Reuse an existing migration version with different contents.
- Perform a destructive or narrowing type conversion.
- Make an existing nullable column required before data is backfilled and all
  deployed code writes it.
- Add a constraint that the existing backend can violate.
- Access another app schema or control-plane, auth, role, or Vault objects.

The cloud enforces these rules with database privileges and catalog-aware
semantic validation while holding the app advisory lock. It revalidates
immediately before execution rather than trusting artifact preflight alone.
`SET NOT NULL`, drops, renames, narrowing conversions, and enforcing existing-
table constraints are contract-only. A safe default must be immutable,
side-effect-free, and must not make existing writes invalid. Index creation on
existing tables uses a specialized bounded-lock operation rather than an
unbounded ordinary statement.

Each migration bundle and its ledger writes execute atomically in one database
transaction with a short `lock_timeout`, per-statement timeout, and total stage
deadline. Operations that cannot run transactionally are unsupported in the
first version. The Codex prompt repeats the rules but is not the safety
boundary.

### Compatible writer behavior

When a schema value moves from an old representation to a new one, Codex must
produce every active writer so it temporarily supports both. The old
representation remains authoritative during coexistence. For example:

```text
write: name and full_name
read:  name
```

The writer switches reads to `full_name` only in a later release after all
active writers advertise the dual-write capability and reconciliation proves
that `name` and `full_name` agree. This avoids stale `full_name` data when an old
backend writes only `name` during the transition.

The new backend may introduce the capability in the same aggregate before the
backfill. AIOS rejects frontend manifests and database policies that permit
browser roles to insert, update, or delete app-table rows. Frontend Supabase
access is limited to authentication and explicitly read-only data access.

A manifest declaration alone is not proof of a writer capability. The build
must run compatibility tests tied to the exact server image digest, including
negative and dual-write cases. The deployed runtime must
also attest its release identity and capability set through the health or
release metadata contract before the coordinator treats the capability as
active. These checks establish release provenance and exercise the declared
contract, but they cannot mathematically prove arbitrary application behavior;
the remaining business-logic correctness is an explicit application-level
assumption.

### Controlled backfills

Codex declares a backfill definition, but AIOS Cloud executes it with an
app-scoped restricted database role. The first version supports a narrowly
validated, cursor-based update contract rather than arbitrary SQL.

Each backfill has:

- A stable ID and immutable definition checksum.
- One app-local table and a stable, unique, non-null supported cursor.
- Structured, allowlisted source columns, target columns, assignments, and
  predicates.
- An authoritative representation and required active-writer capability.
- A required database compatibility generation.
- A bounded batch size and statement timeout.
- An idempotent reconciliation predicate, such as the target differing from
  the authoritative source.
- A persisted cursor, processed-row count, attempt count, and last error.
- A completion verification condition.

Trusted cloud code generates parameterized SQL and executes it through a
purpose-limited backfill role or equivalent transaction-local grants. The role
is restricted to the declared table, source columns, target columns, and
cursor; it is neither the broad runtime role nor the schema-owning migration
role.

The worker commits the user-data batch first and its control-plane checkpoint
second. A crash between those commits repeats an idempotent batch safely; a
checkpoint is never advanced before the data commit is known to have
succeeded. After reaching the cursor boundary, the worker performs full-range
residual sweeps until the completion predicate reports zero eligible or
divergent rows while the all-writers capability gate remains true. This covers
UUID ordering, rows inserted behind the cursor, rows changed after an earlier
scan, and previously locked rows. The completion verifier, not the cursor
alone, is authoritative.

A failed backfill does not remove the old schema, so compatible writers remain
usable and the job can be retried.

Complex data transformations outside the controlled contract require a
separately reviewed migration path and are not generated or executed
automatically.

### Contract migrations

Removing the old representation is always a later, database-only deployment.
A contract migration proceeds automatically only after machine-enforced proof
that:

- The backfill completed successfully.
- The active server declares compatibility with the next database generation
  and no longer reads or writes the old representation.
- Older incompatible composed snapshots are explicitly marked ineligible for
  rollback.
- The migration remains scoped to the app database objects.

Applying the contract bundle advances the logical database compatibility
generation. This eligibility barrier is independent of artifact retention:
old artifacts may still exist but cannot be selected for rollback. Database
history always moves forward. If a schema change must be undone, Codex creates
a new reviewed corrective migration.

Because app data and control-plane state may use different databases, contract
application uses a conservative durable protocol:

1. Persist a contract intent and target generation in the control plane.
2. Mark incompatible snapshots rollback-ineligible before schema removal.
3. Apply the user-database transaction and record the authoritative generation
   in the migration ledger atomically with the contract migrations.
4. Mark the control-plane intent complete only after reading that ledger.

On restart, deployment and rollback remain blocked while a contract intent is
unresolved. Recovery reconciles the authoritative user-database ledger before
changing eligibility or admitting more work. Premature rollback ineligibility
is conservative and recoverable; stale eligibility after schema removal is not
allowed.

## Server deployment contract

The server worker:

1. Downloads the verified release artifact.
2. Creates the declared server build context.
3. Builds in an isolated environment without user secrets or provider
   credentials available to generated build steps.
4. Pushes and records the image by immutable digest.
5. Persists a provider-operation intent and stable correlation identity.
6. Updates the existing DigitalOcean App in place.
7. Waits for DigitalOcean completion and verifies health plus the expected
   AIOS release/deployment identity.
8. Records the observed provider deployment and resulting URL internally.

If a request outcome is ambiguous, a retry first queries DigitalOcean using
the persisted correlation identity. It adopts an already-created provider
operation instead of blindly issuing another update.

The stable AIOS route does not provide backend blue/green isolation. The status
must therefore report `backend_rollout_started` or `backend_updated` as a live
effect as soon as applicable.

## Frontend and routing contract

- Stable DNS and hostname allocation are app infrastructure, not per-release
  resources.
- Database-only apps do not reserve or activate public routes.
- Vercel creates an immutable candidate deployment.
- Candidate verification checks the expected frontend release and its API
  integration against the healthy backend.
- The cloud derives routing targets from verified provider records; the client
  never submits a provider URL.
- Every first public deployment activates its server-only, frontend-only, or
  full-stack route from verified provider records. Later public deployments
  advance the route's composed-release metadata even when an in-place server
  target URL is unchanged.
- Public route activation or advancement uses the expected current route
  version and fails rather than overwriting a newer route state.
- Unknown or inactive hostnames never fall through to another tenant.
- Provider origin URLs remain internal unless needed for restricted operator
  diagnostics.

After activation or advancement, AIOS verifies the canonical hostname, TLS,
app response, critical API path, CORS behavior where applicable, and expected
release identity.

## Serialization, leases, retries, and recovery

### Per-app serialization

The coordinator permits only one aggregate deployment to hold the app execution
lock. Repeated submission of the same handoff returns that deployment. A
different handoff receives `deployment_in_progress` while provider or database
work is running. A preflight-only `action_required` deployment does not hold the
execution lock and may be superseded by a newer handoff as defined above.

### Component attempts

The aggregate deployment owns immutable numbered component attempts. A retry
does not erase prior attempts or mutate their history.

### Worker execution

Workers execute at-least-once jobs. Reliability comes from idempotency and
reconciliation, not from assuming exactly-once execution:

- Claims contain a monotonically increasing fencing generation.
- Workers heartbeat independently of long provider calls.
- State updates and completions require the current lease and generation.
- Each provider mutation has a stable idempotency or discovery identity.
- Provider intent is stored before the external call.
- Unknown outcomes are reconciled before another mutation.
- State transition, event append, dependency update, and notification outbox
  enqueue happen in one database transaction.
- Transient retries use bounded exponential backoff with jitter and a maximum
  attempt count.

The coordinator, not the worker, is responsible for eventually resolving a job
to a terminal or action-required state.

For an ambiguous DigitalOcean update, reconciliation searches recent provider
deployment history by the persisted AIOS correlation identity and waits through
a bounded provider-visibility grace period. If the cloud cannot establish that
the first request was rejected or absent, it does not issue another automatic
`PUT`; it remains retryable with an operator diagnostic rather than risking a
second effective mutation.

### Retry classification

Failures are classified as:

- `source_correction_required`: invalid source, manifest, build definition, or
  incompatible migration. Requires a new Codex handoff.
- `action_required`: a user must provide a missing secret binding. Resume the
  same deployment. This state is available only before mutation begins.
- `retryable`: transient cloud, worker, storage, or provider failure. Retry the
  same deployment after reconciliation.
- `terminal`: safe automatic retry is exhausted or impossible. Preserve the
  diagnostic record and require explicit operator or user action.

If a required secret is deleted, expires, or becomes unreadable after mutation
has begun, the deployment becomes `failed` with a user-remediable retryable
error rather than returning to `action_required`. After the binding is
restored, the caller uses `retry_app_deployment`; resume is reserved for the
pre-mutation state.

## Failure behavior

The plan does not claim that every failure leaves the complete prior release
untouched. It reports the actual live effects:

- Failure before provider mutation leaves the live app unchanged.
- Failure after schema expansion may leave an expanded but backward-compatible
  schema in place.
- Failure during or after the DigitalOcean update may leave the backend rollout
  partially or fully applied. DigitalOcean controls provider rollback behavior.
- Failure during backfill leaves the old schema intact and the cursor available
  for retry.
- Frontend failure leaves the previous frontend route active, while a newly
  deployed compatible backend may already be live.
- Public route activation failure leaves the prior composed route active. On a
  first server-only deployment there may be no prior public route, so the
  backend provider URL may be healthy while the canonical hostname remains
  unavailable.

Every error response contains a stable safe error code, sanitized message,
failing stage, retryability classification, and diagnostic ID. Raw provider,
build, database, and secret-bearing details remain in restricted operator logs
and are never returned to the model.

## Security invariants

- Every API call authenticates the caller and scopes handoff, release,
  deployment, route, provider resource, secret binding, and database records to
  the same owner and app.
- Opaque IDs are never treated as authorization.
- Artifacts contain secret references only, never secret values.
- Builds receive no runtime secrets or provider credentials.
- Provider adapters use separate least-privilege credentials.
- Secret values are resolved just in time, sent only to the intended runtime,
  and never written to events, artifacts, responses, or build logs.
- Provider callbacks and worker completions are authenticated and idempotent.
- Generated database operations execute through an app-scoped role with
  statement, lock, object, and schema boundaries.
- Public routing targets are resolved from trusted provider records and cannot
  be supplied by the LLM or client.

## Internal durable model

The main agent sees four concepts:

- Release.
- Aggregate deployment.
- Component status.
- Deployment events/status.

The internal implementation retains normalized durable records as needed,
including:

- Apps and ownership.
- Immutable releases and verification evidence.
- Aggregate deployments and per-app locks.
- Composed app snapshots containing exact inherited or newly deployed
  component versions, base snapshot, route version, and database compatibility
  generation.
- Component attempts and dependency edges.
- Idempotency and completion receipts.
- Worker leases and fencing generations.
- Provider operation intents and observed provider resources.
- Stable routes and route versions.
- Secret bindings and secret-access audits.
- Database resources, migrations, backfill jobs, and checkpoints.
- Append-only events and notification outbox records.
- Device-side handoff and artifact receipts.

Provider IDs and internal relationships remain hidden behind the aggregate API.

## Codex deployment instructions

The deployment-aware Codex prompt must include these rules:

1. Commit all deployable source and return only a registered handoff.
2. Never call provider or cloud deployment tools directly.
3. Use expand-and-contract database changes.
4. Do not drop, rename, narrow, or prematurely constrain existing schema in an
   ordinary deployment.
5. When introducing a replacement field, keep the old representation
   authoritative first, generate dual-write behavior in the server, and declare
   the required writer capability plus controlled backfill.
6. Keep the new backend compatible with the currently live frontend for at
   least the rollout window.
7. Browser/frontend code must never mutate app tables directly through
   Supabase or another database client. Route persistent creates, updates, and
   deletes through the server API. If an otherwise frontend-only app needs
   persistent writes, add and declare a server component. Frontend Supabase
   usage is limited to authentication and explicitly read-only access.
8. Put schema removal in a later database-only contract deployment; the cloud
   must reject it unless all compatibility and rollback-eligibility gates pass.
9. Never place secret values in source, manifests, migrations, backfills, or
   logs.

Cloud validation enforces the corresponding safety rules. Prompt instructions
alone are not considered enforcement.

## Implementation sequence

Implementation is split into six separately reviewable plans. A phase starts
only after the preceding phase's exit gate passes:

1. [Freeze the aggregate contract](simplified-deployment-phases/phase-1-contract.md)
2. [Build the crash-safe local facade](simplified-deployment-phases/phase-2-local-facade.md)
3. [Build the cloud aggregate coordinator](simplified-deployment-phases/phase-3-coordinator.md)
4. [Enforce database compatibility and backfills](simplified-deployment-phases/phase-4-database.md)
5. [Add provider orchestration and verification](simplified-deployment-phases/phase-5-providers.md)
6. [Cut over the agent and run end-to-end validation](simplified-deployment-phases/phase-6-cutover.md)

The [phase index](simplified-deployment-phases/README.md) summarizes the
dependency chain, review boundaries, and final outcome.

## Required acceptance tests

Before cutover, automated tests must prove:

1. Local validation rejection and transient pre-submission failure return the
   documented error envelope without inventing a deployment ID.
2. Repeating an accepted handoff returns the same release and deployment.
3. A lost response after each irreversible boundary is recoverable.
4. A different deployment cannot acquire the execution lock while provider or
   database work is running.
5. An abandoned preflight `action_required` deployment can be superseded by a
   newer handoff; resume and retry races cannot revive an older generation.
6. Missing secrets resume only after the cloud verifies the binding.
7. A contract migration proceeds without user interaction only when every
   compatibility gate passes; any failed gate rejects it before database
   mutation.
8. Lease expiry during each provider call does not cause a duplicate effective
   mutation or stale completion, including delayed DigitalOcean visibility.
9. Failure in migration N atomically rolls back every new migration and ledger
   write from that bundle, and lock/stage deadlines are enforced.
10. Catalog-aware validation rejects premature constraints, narrowing changes,
    mixed code-plus-contract releases, and expand operations that violate the
    currently live schema.
11. Schema expansion followed by server failure leaves the previous backend
    schema-compatible.
12. A same-deployment backfill is rejected unless the server is the sole writer
    and its required writer capability is healthy.
13. Frontend artifacts or database policies that allow browser roles to mutate
    app tables are rejected; persistent mutations must use the server API.
14. Old-authoritative dual writes plus residual sweeps repair null and divergent
    targets, including rows inserted or changed behind a UUID cursor.
15. A crash before batch commit, after batch commit but before checkpoint, and
    after checkpoint always converges without skipped or corrupt rows.
16. A database-only contract deployment advances the compatibility generation
    only after all-writer proof and completed backfills.
17. The first server-only, frontend-only, and full-stack deployment activates a
    canonical route; later activation cannot overwrite a newer route version.
18. A frontend failure leaves the previous frontend route active and reports
    any backend live effect.
19. Database-only deployments create no public route.
20. Public verification checks the expected release, API integration, and
    canonical hostname rather than only a generic health response.
21. Omitted existing components are inherited into the composed snapshot and
    cannot be silently removed.
22. Rollback of a backend-updated/frontend-failed aggregate restores its base
    composed snapshot only when the database compatibility generation permits
    it; database-only rollback is rejected.
23. Cross-owner, cross-app, invented, and mixed IDs are rejected.
24. No secret value or raw provider credential appears in artifacts, events,
    logs returned to the model, or API responses.
25. Legacy mutation paths cannot bypass the aggregate app lock, and existing
    and new clients can read state during API migration.
26. A secret lost after mutation begins produces a failed retryable deployment,
    and restoring it permits retry but not preflight resume.
27. A release that advertises a writer capability but fails its digest-bound
    dual-write compatibility test cannot activate that capability or start the
    backfill.
28. Expand and contract migrations use one contiguous global version ledger;
    duplicate, changed, missing, and out-of-order history is rejected.
29. Crashes before contract intent, after rollback ineligibility, after the
    user-database commit, and before control-plane completion all reconcile from
    the authoritative migration generation without permitting unsafe rollback.

## Deferred work

The following are intentionally outside this implementation plan and should be
tracked separately:

- Mid-flight deployment cancellation.
- Artifact, image, release, event, and provider-resource retention policies.
- Garbage collection and long-term storage reclamation.
- Multiple deployment environments or preview databases.
- Blue/green or release-specific DigitalOcean backends.
- Canary traffic, progressive delivery, and automatic rollback based on an
  observation window.

These omissions do not change the aggregate API direction. They may add
internal states or optional lifecycle tools later without returning component
or provider orchestration to the main agent.
