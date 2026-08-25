# Phase 2: build the crash-safe local facade

Status: completed on 2026-08-21; Phase 3 now uses this facade.

## Goal

Turn one committed Codex handoff into one immutable cloud release and one
aggregate deployment submission, even across crashes and lost responses.

## Depends on

[Phase 1](phase-1-contract.md) has passed its exit gate.

## In scope

- Add the device-facing `deploy_app(handoff_id)` operation.
- Persist a durable local operation keyed by owner, app, handoff, source commit
  and tree, and the single live target.
- Claim each handoff once and archive committed Git objects rather than mutable
  worktree bytes.
- Validate the artifact and manifest before upload.
- Register expected artifact identity and upload with conditional-create
  semantics.
- Persist handoff-to-release and release-to-deployment receipts before cleanup
  or response delivery.
- Submit the cloud deployment with a stable idempotency key.
- Replay safely from every persisted boundary.

## Out of scope

- Sequencing database, server, and frontend stages in the cloud.
- Executing provider or database mutations.
- Main-agent cutover from the legacy tools.

## Durable boundaries

The local operation records, in order:

1. Handoff ownership and source identity verified.
2. Handoff claimed.
3. Artifact sealed and locally validated.
4. Artifact registered.
5. Artifact uploaded and cloud-verified.
6. Release receipt persisted.
7. Disposable worktree cleanup recorded.
8. Aggregate submission accepted.
9. Aggregate deployment receipt persisted.

Every step first recovers an existing result before attempting new work.

## Required tests

- Local validation failures return the canonical error envelope without a fake
  deployment ID.
- Repeating an accepted handoff returns the same release and deployment.
- Injected crashes before and after every durable boundary converge without a
  duplicate upload, release, or deployment.
- A lost cloud response recovers by idempotency key before resubmission.
- Cleanup never runs before the release receipt is durable.
- Artifact, log, and response fixtures contain no secret values or provider
  credentials.

## Exit gate

Crash-injection tests prove that upload, receipt persistence, cleanup,
submission, and response delivery cannot duplicate or lose the operation.

## Implementation notes

- The facade and its canonical `deploy_app(handoff_id)` wrapper were kept
  internal through Phases 2–5. Phase 6 registered it as the sole normal
  deployment entry point and removed the legacy main-agent mutation chain.
- Phase 3 replaced the temporary ordered-pipeline compatibility seam. The
  facade now submits the registered artifact and immutable source commit to the
  cloud aggregate coordinator and persists its `dep_*` identifier.
- The device facade performs no database or provider mutation. Stable-route
  creation and component sequencing remain cloud responsibilities in later
  phases.
- The durable local operation is also the pre-cleanup handoff-to-release
  receipt. The legacy artifact receipt becomes readable only after its
  `cleanup_status` is durably `removed`, so an incomplete new operation cannot
  poison an already usable artifact receipt.

## Exit-gate evidence

- Crash injection covers every durable boundary from handoff verification
  through response-receipt persistence and converges on one artifact and one
  aggregate deployment.
- Lost upload and lost aggregate-submission responses are replayed with stable
  content and idempotency identities; neither creates a second effective
  operation.
- Cleanup resumes from a persisted `cleanup_pending` lifecycle state.
- Secret-pattern rejection proves the canonical response and durable journal do
  not contain the rejected value, and validation failures contain no invented
  deployment ID.
- Focused facade, cloud-client, and aggregate-contract suite after the Phase 3
  connection: 56 passed.
- Broad repository suite excluding the pre-existing stateful
  `tests/test_tools.py` process-session smoke script: 257 passed, 16 skipped.
- Ruff lint and diff whitespace checks pass for all Phase 2 files.
