# Simplified deployment implementation phases

Status: Phases 1–5 are implemented. The Phase 6 public cutover is implemented,
but final completion is blocked on wiring the separate production worker to
consume aggregate jobs and proving one API-to-worker deployment reaches
`active`.

The master architecture and product decisions remain in
[`simplified-deployment-plan.md`](../simplified-deployment-plan.md). This
directory turns that design into six independently reviewable implementation
phases.

## Delivery rule

Implement one phase at a time. At the end of each phase:

1. Run the phase's required tests.
2. Demonstrate its exit gate with recorded test evidence.
3. Review the diff before starting the next phase.
4. Keep unfinished later-phase behavior behind internal interfaces; do not
   partially cut the main agent over early.

## Phase sequence

| Phase | Outcome | Depends on |
| --- | --- | --- |
| [1. Contract](phase-1-contract.md) | Stable aggregate API and manifest-v2 models | Existing deployment system |
| [2. Local facade](phase-2-local-facade.md) | One replay-safe device-side `deploy_app` operation | Phase 1 |
| [3. Coordinator](phase-3-coordinator.md) | One serialized cloud deployment per app | Phase 2 |
| [4. Database](phase-4-database.md) | Safe expand, backfill, and automatic contract gates | Phase 3 |
| [5. Providers](phase-5-providers.md) | Reconciled provider changes and verified public activation | Phase 4 |
| [6. Cutover](phase-6-cutover.md) | Aggregate public surface implemented; production worker wiring remains | Phase 5 |

## What remains simple for the caller

After Phase 6, the caller has one normal path:

```text
deploy_app(handoff_id)
        ↓
get_app_deployment(deployment_id)
```

`resume_app_deployment` is used only for a missing secret binding.
`retry_app_deployment` is used only for a retryable failed deployment.
`rollback_app_deployment` creates a new compatible release from the captured
base snapshot.

## Deferred across all phases

- Mid-flight cancellation.
- Retention and garbage collection.
- Multiple environments and preview databases.
- Blue/green DigitalOcean backends, canaries, and progressive delivery.
