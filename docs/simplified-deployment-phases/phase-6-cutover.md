# Phase 6: cut over the agent and validate end to end

Status: cutover surface implemented on 2026-08-22, but the exit gate is blocked
because the separately deployed production worker does not yet consume
aggregate jobs.

## Goal

Make the aggregate deployment workflow the only mutation path exposed to the
main agent and prove it across every supported app composition and failure
class.

## Depends on

[Phase 5](phase-5-providers.md) has passed its exit gate.

## In scope

- Expose the final aggregate tools to the main agent:
  - `deploy_app`
  - `get_app_deployment`
  - `resume_app_deployment`
  - `retry_app_deployment`
  - `rollback_app_deployment`
- Replace all multi-tool deployment sequencing in agent and Codex prompts.
- Disable legacy component mutation tools for the main agent after existing
  deployments drain; keep compatible read adapters as needed.
- Verify that completion is claimed only for `status=active`, with a verified
  canonical URL whenever the composed app has a public route.
- Run the complete acceptance and regression matrix.

## Supported scenario matrix

- Frontend-only app.
- Server-only app.
- Database-only app.
- Full-stack app.
- Expand migration plus compatible server and backfill.
- Later database-only contract migration.
- Missing-secret resume.
- Transient retry after reconciliation.
- Permanent source correction.
- Compatible rollback and rejected incompatible rollback.
- First deployment and update of an existing composed app.

## Required tests

- MCP/tool registry exposes the aggregate mutation surface and no legacy
  component mutation path to the main agent.
- The main agent never sequences database, server, and frontend IDs itself.
- Every scenario above reaches the documented terminal state and reports live
  effects accurately.
- Existing read clients can inspect old and new deployments during rollout.
- Cross-owner and cross-app access remains rejected across every public tool.
- No secret value, provider credential, internal route ID, or component
  deployment ID leaks through model-facing responses or logs.
- Full deployment, Codex orchestration, prompt, and cloud-client regression
  suites pass.

## Exit gate

The main agent uses one aggregate deployment path, never claims success before
the aggregate is active, and receives a verified canonical URL for every public
app.

The exit gate is not yet satisfied. The aggregate POST persists a queued job,
but the production worker currently claims only legacy component deployments.
No runtime code drives aggregate component attempts, backfills, release
verification, route activation, or final status to `active`; the existing tests
exercise those stores directly. Completing the phase requires coordinated
changes in the separate `aios-deploy-worker` repository and an API-to-worker
test that reaches `active` without direct store calls.

## Implementation notes

- The main-agent registry now exposes only `deploy_app`,
  `get_app_deployment`, `resume_app_deployment`, `retry_app_deployment`, and
  `rollback_app_deployment` for deployment mutation and control.
- The deployment prompt passes only the trusted completed handoff ID into
  `deploy_app`. It explicitly forbids the main agent from sequencing database,
  server, frontend, provider, or route identifiers.
- Completion language is tied to the canonical aggregate response. `active` is
  the only successful terminal state; public apps additionally require
  `live=true` and a control-plane-issued `canonical_url`.
- Codex deployment jobs no longer receive the legacy deployment MCP server.
  Their deploy flag means only “prepare a committed, validated workspace
  handoff.” The host performs the aggregate submission after Codex completes.
- Model-facing aggregate reads are validated through the strict canonical
  contract, which excludes component deployment IDs, route IDs, provider
  resource IDs, provider operation IDs, credentials, and secret values.
- Existing component, pipeline, event, and route reads remain available as
  internal rollout adapters so older deployments can still be inspected.

## Legacy code removed

- Removed the old main-agent artifact, route-preparation, component-pipeline,
  route-activation, and component-rollback mutation wrappers.
- Removed the Codex-side deploy MCP configuration, component-call tracking,
  deployment completion guard, and deploy follow-up turns.
- Removed the typed error module used only by the deleted legacy main-agent
  mutation chain and deleted its obsolete tests.
- New component submissions through the legacy deploy MCP are disabled by
  default. Cloud-side legacy workers and read paths remain so existing jobs can
  drain and remain inspectable. Removing their underlying endpoints and client
  methods still requires proof that production has no in-flight legacy work.

## Exit-gate evidence

- Phase 6 registry, prompt, cloud-client, canonical-response, identifier, and
  leak-boundary tests pass: 27 passed.
- The connected deployment/Codex regression selection passes: 99 passed and
  1 skipped.
- Full `mini-aios` suite excluding the pre-existing stateful
  `tests/test_tools.py` process-session smoke script: 245 passed and 16 skipped.
- Full `aios-cloud` suite: 132 passed. Together with the Phase 3–5 scenario
  tests, this covers app serialization, all component compositions, missing
  secrets, retry fencing, migration/backfill/contract gates, provider
  reconciliation, canonical routing, partial live effects, tenant isolation,
  and compatible/incompatible rollback.
- Ruff passes for every Phase 6 file, and both repositories pass whitespace
  validation.
- No live Supabase migration or provider deployment was performed during this
  phase.

These passing tests validate the cutover contract and the internal coordinator
pieces, but they do not override the missing production aggregate worker noted
above.
