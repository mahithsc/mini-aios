# Phase 5: add provider orchestration and verification

Status: implemented on 2026-08-22; ready for phase review before Phase 6.

## Goal

Reuse the existing provider machinery behind the aggregate coordinator while
making every ambiguous external operation recoverable and every public release
verifiable.

## Depends on

[Phase 4](phase-4-database.md) has passed its exit gate.

## In scope

- Provider-operation intents persisted before GitHub Actions, DigitalOcean, and
  Vercel mutations.
- Stable provider correlation identities and post-timeout reconciliation.
- Server images recorded and selected by immutable digest.
- In-place DigitalOcean update health and release-identity verification.
- Immutable Vercel candidate deployment and verification.
- Disclosure of partial live effects from backend rollout.
- Composed-release verification across database generation, server API,
  frontend, and canonical hostname.
- Stable route activation/advancement guarded by the expected current route
  version so an older deployment cannot overwrite a newer one.
- Compatible aggregate rollback to the captured base snapshot.

## Out of scope

- Blue/green backends, canaries, and zero-downtime guarantees.
- Cancellation, retention, and garbage collection.
- Main-agent cutover.

## Required tests

- Lease expiry during each provider call cannot create a duplicate effective
  mutation or stale completion.
- Delayed DigitalOcean visibility is reconciled before another update.
- The first server-only, frontend-only, and full-stack release receives a
  canonical route.
- A stale route-version update is rejected rather than overwriting the winner.
- Frontend failure leaves the previous frontend route active and reports any
  backend live effect.
- Database-only deployment creates no public route.
- Verification checks the expected release identity, API integration, and
  canonical hostname rather than a generic health response.
- Rollback after backend success/frontend failure restores the base snapshot
  only when its database generation is compatible.
- Database-only rollback is rejected.

## Exit gate

Ambiguous provider outcomes are adopted rather than duplicated, partial live
effects are visible, and public activation cannot overwrite a newer route.

## Implementation notes

- Provider mutations now have a durable intent containing a stable correlation
  ID and a checksum of the non-secret request identity. The intent is committed
  before the external call. Replays reconcile an existing intent instead of
  automatically issuing a second mutation.
- GitHub Actions builds, DigitalOcean App updates, and Vercel candidates share
  one fenced mutation protocol. Completions from stale workers are rejected;
  another worker can adopt the provider result by the same correlation ID.
- Ambiguous DigitalOcean outcomes remain non-repeatable through a visibility
  grace period. Recent deployment history can be searched by the correlation
  identity; another update is allowed only after the operation is explicitly
  recorded as absent.
- Server releases are selected by immutable image digest. Health verification
  can require the exact release identity from the response rather than treating
  an arbitrary successful health response as proof.
- Vercel's aggregate path creates an immutable candidate without advancing the
  Vercel production target. AIOS advances only its stable canonical route after
  candidate verification.
- Candidate receipts are derived from fenced, verified provider records. They
  bind the database generation, component release identities, server digest,
  frontend API integration, and trusted provider URLs into one composed
  release.
- Route activation derives targets from that receipt and uses the expected
  current route version in the update. A stale deployment fails the
  compare-and-swap instead of overwriting the winner.
- A frontend-only update inherits the prior verified backend and retains
  full-stack routing. If its candidate fails, the previous frontend route stays
  active while backend live effects remain visible in deployment status.
- Database-only apps allocate no route and can complete as non-public releases.
  Compatible rollback queues a new forward-moving aggregate release targeting
  the captured base snapshot; database-only or generation-incompatible rollback
  remains rejected.

## Exit-gate evidence

- Phase 5 provider and routing tests: 15 passed. They cover intent replay,
  delayed provider visibility, lease loss during each of the three provider
  mutations, first server/frontend/full-stack routes, stale route CAS, exact
  release identity, database-only completion, partial backend effects,
  inherited full-stack routing after frontend failure, and compatible rollback.
- Full `aios-cloud` suite: 132 passed.
- Full `mini-aios` suite excluding the pre-existing stateful
  `tests/test_tools.py` process-session smoke script: 257 passed and 16 skipped.
- The Phase 5 control-plane migration was added but was not applied to a live
  Supabase project. No DigitalOcean or Vercel deployment was started.
