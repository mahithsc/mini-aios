# Phase 1: freeze the aggregate contract

Status: completed on 2026-08-21; Phase 2 may build on this contract.

## Goal

Define the complete public and manifest contracts before adding new runtime
behavior. Existing component deployments must remain readable during rollout.

## In scope

- Versioned models for:
  - `deploy_app`
  - `get_app_deployment`
  - `resume_app_deployment`
  - `retry_app_deployment`
  - `rollback_app_deployment`
- Canonical aggregate status, stage, component status, effect state,
  live-effect, required-action, and error-code enums.
- One discriminated success/error response envelope.
- Compatibility adapters from current component deployment responses to the
  aggregate read model.
- Manifest version 2 models for expand migrations, structured backfills,
  contract migrations, database compatibility generations, server writer
  capabilities, and canonical checksums.
- Validation that browser/frontend components cannot declare database writer
  capabilities. Source and database-policy enforcement arrives in Phase 4.

## Out of scope

- Uploading or submitting an aggregate release.
- Aggregate coordinator records or per-app execution locks.
- Executing migrations, backfills, or provider operations.
- Changing the main agent's deployment tools.

## Deliverables

1. Provider-independent request and response models with explicit contract
   version.
2. Strict parsers that reject unknown states and invalid state combinations.
3. Manifest-v2 parser and canonical checksum fixtures.
4. A read adapter for legacy component deployment records.
5. Contract documentation generated or checked from the same canonical model.

## Required tests

- Every documented aggregate status and stage round-trips.
- Success and error envelopes cannot be confused.
- `action_required` accepts only missing-secret metadata and never secret
  values.
- Cross-app, invented, and mixed identifiers are rejected. Cross-owner access is
  enforced by the authenticated facade and coordinator in Phases 2 and 3.
- Manifest-v1 remains readable but cannot request backfills or contract work.
- Manifest-v2 rejects mixed expand-and-contract releases, invalid generation
  ranges, unstable checksums, and frontend writer capabilities.
- Representative existing deployment records remain readable through the
  compatibility adapter.

## Exit gate

Contract tests cover every state, canonical checksums are deterministic, and
no existing in-flight deployment becomes unreadable.

## Exit-gate evidence

- Aggregate contract and legacy adapter tests cover every public status, stage,
  success/error discrimination, invalid state combinations, identifier scope,
  and current blocked-component pipeline snapshots.
- Manifest tests cover version-1 serialization compatibility, version-2
  expand/backfill/contract shapes, database-only contract enforcement,
  frontend writer rejection, compatibility ranges, writer capabilities, and
  fixed canonical checksum fixtures.
- Focused deployment suite: 98 passed, 1 skipped.
- Broad repository suite excluding the pre-existing stateful
  `tests/test_tools.py` process-session smoke script: 238 passed, 16 skipped.
- Ruff lint and formatting checks pass for all Phase 1 files.
