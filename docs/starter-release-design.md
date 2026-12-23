# Governed AI Starter release design

**Status** — All nine stages are implemented on `main` and verified in end-to-end PostgreSQL 18, Docker, proxy, Chromium, and upgrade CI. The [demo walkthrough](demo.md) includes the acceptance checks. The nine changes below describe the intended behavior and acceptance tests. The finding numbers refer to the original engineering review.

## What a developer should be able to verify

Run the Notes example with a local mock and no provider key. Inspect the text and destination, withdraw consent, then confirm the mock received no request. With consent restored, approve a fresh preview and generate a draft. The note stays unchanged until a person chooses to save.

```mermaid
flowchart TD
    A[Select a note] --> B{Permission, consent and route available?}
    B -->|No| C[Explain denial, zero model calls]
    B -->|Yes| D[Preview redacted text and destination]
    D -->|Edit| D
    D -->|Approve| E{Preview still valid and policy allows send?}
    E -->|No| C
    E -->|Yes| F[Send to selected backend and show draft]
    F -->|Discard| G[Note unchanged]
    F -->|Save| H{Revision current?}
    H -->|No| I[Preserve draft and show latest note]
    H -->|Yes| J[Save once and record decision]
```

## What belongs in the starter

Keep one Notes example, the existing FastAPI and PostgreSQL stack, and the local mock. Fix issues that can lose work, disclose data, or teach a misleading guarantee. Use a short deployment guide for controls that depend on the operator or provider. Leave production infrastructure and internal business logic outside the starter.

## Milestone 1 · Make the example safe to rerun and share

### PR 1 · Repeatable setup and independent tests — finding 1

- [x] Make `deploy/scripts/init_dev.sh` create missing secrets only on a fresh install. A complete installation is a no-op. A partial installation stops before writing, with recovery instructions. Preserve custom provider keys and existing `.env` settings. Wait for PostgreSQL readiness before role bootstrap.
- [x] Document [backing up the database](dev-recovery.md) and matching keys, and restoring both in a disposable environment. Keep rotation separate from initialization.
- [x] Give the PostgreSQL conformance test its own catalogue fixture and reset global state after the test. Require a captured request for each expected successful AI step. Test denials separately.

**Pass when** a second setup preserves all secret files and an encrypted note remains readable after restart. A partial setup changes no files. The PostgreSQL test passes alone and in the suite. A positive canary test with zero adapters fails.

### PR 2 · Prevent lost edits and oversized requests — findings 3 and 10

- [x] Add a note revision in a new starter migration. Require it on updates and draft saves. Check revision and authorization atomically, increment the revision on success, and return a conflict for a stale authorized writer.
- [x] Keep the unsaved draft visible on conflict. Show the latest note before the user decides to merge, copy, or discard the draft.
- [x] Align the assistant's preview and send limits after formatting and redaction, including byte limits. Treat the note's save capacity separately. Show remaining space and provide trim or copy options.

**Pass when** two tabs cannot overwrite each other's changes, including during draft approval. A valid 6,000-character note with the title “Launch” no longer yields an approved preview that fails unchanged at execution. Cover Unicode, expanded redaction tokens and an append that exceeds capacity. Never silently truncate.

### PR 3 · Preserve team work and private titles — findings 2 and 7

- [x] Revoke access immediately. Replace the implicit member-to-note deletion cascade with an explicit disposition before purge. Keep workspace deletion working.
- [x] Allow [member recovery](../editions/starter/README.md#member-recovery) for one calendar month from removal. Keep private notes accessible only to their author after reinstatement. At expiry, permanently delete private notes on the next successful hourly cleanup, even if team notes still need a new owner.
- [x] Let the workspace owner reassign shared and restricted notes to an active owner or editor who already has access. Preserve visibility. Report outstanding transfers and retain the disabled member record until the team notes have a new owner.
- [x] Hide other authors' private titles in trash, including existing entries. Check restore permissions and preserve the original visibility when restoring.

**Pass when** day-eight cleanup still allows reinstatement, month-end deadlines work in leap and ordinary years, and cleanup after expiry deletes private notes without sending them to trash. Team notes survive with or without a recipient. The workspace owner cannot see or restore another author's private notes, including legacy trash entries.

### PR 4 · Define whose consent applies — finding 9

- [x] Record [note-specific consent history](../editions/starter/README.md#whose-consent-is-required) from active membership and visibility. Keep prior participants and minimum sensitivity through edits, reassignment, trash and member purge. Block AI when historical eligibility is uncertain and explain why without revealing private details.
- [x] Preserve managed-account restrictions. Explain why membership cannot identify people mentioned in arbitrary text.

**Pass when** a newly created shared note can use AI after all required active participants consent, even during another member's removal window. Removing someone never silently authorizes AI for their historical content. Repeat after purge.

## Milestone 2 · Make the governance promise observable

### PR 5 · Match the preview to a usable destination — findings 5 and 6

- [x] Align backend IDs and quality tiers in the core and AI service. Preview only destinations that policy permits and the configured runtime can serve. Explain unavailable local inference without lowering the capability's requirements.
- [x] For regional cloud processing, require an [approved mapping](ai-destinations.md) of region, deployment, endpoint and model that agrees with the proxy configuration. Reject missing or inconsistent mappings. Identify mock destinations plainly. Document what the operator must verify with the provider about processing location and retention.

**Pass when** a compatible local mock works with cloud disabled. An insufficient local tier is unavailable before approval. An explicit local request never falls back to cloud. A mismatched regional destination receives zero requests. The mock tests establish routing behavior only.

### PR 6 · Enforce review at the API boundary — findings 4, 8 and part of 12

- [x] Make the server own the policy version and define when fresh consent is required. Issue a short-lived, single-use [preview reference](../editions/starter/README.md#reviewing-an-ai-request) bound to the workspace, actor, note revision, capability, sensitivity, policy and consent state, final scrubbed text and chosen destination. Avoid persisting raw prompts.
- [x] Project only the fields needed for the action. Re-scrub edited prompts and show the final form again when it changes. Recheck permissions, workspace switch, subject consent and destination immediately before dispatch. Consume the reference atomically.
- [x] Call the feature **known-name redaction** in the UI and docs. Show a synthetic email that remains visible. Explain the difference between approving a send and saving the generated draft.

**Pass when** missing, expired, reused, cross-user, cross-workspace or stale references cause zero model calls. Test revocation after preview, simultaneous submissions, changed text and changed destination. On success, compare the actual decoded mock request to the approved text and destination, including Unicode. Check that the note revision stays unchanged until save.

## Milestone 3 · Make failures visible and publish a reproducible demo

### PR 7 · Explain decisions and export the promised history — findings 11 and 12

- [x] Correlate consent and switch changes, policy version, allow or deny reason, backend, execution outcome and human save using minimal request identifiers. Document [access and retention](../editions/starter/README.md#reviewing-decisions-and-exporting-data). Exclude note text, prompts, drafts and secrets.
- [x] Page through a consistent snapshot with deterministic ordering. Include export scope, date range and counts in a manifest. Record success only after the archive has been generated.

**Pass when** the 5,004-row test exports every eligible row exactly once, including rows with identical timestamps. Failed generation produces no success event. A reviewer can distinguish a denied attempt, a generated draft and a saved draft without seeing the content.

### PR 8 · Report unavailable AI and failed cleanup — findings 13 and 14

- [x] Pass `AI_BUDGET_DISABLED` through Compose. Distinguish process liveness from AI availability. Keep Notes usable when AI is disabled or no adapter is ready.
- [x] Document that budget counters and replay history are process-local and reset on restart. Add [sanitized cleanup failure counts](operations.md#monitor-cleanup) and time of last successful sweep. Keep processing unaffected workspaces.

**Pass when** the disable switch prevents dispatch, zero adapters report unavailable, restart behavior matches the guide, and one failing tenant leaves visible evidence while another tenant completes cleanup.

### PR 9 · Give visitors one proof they can run

- [x] Put a single safe demo command, a screenshot of the preview, and a compact architecture diagram at the top of the README. Use synthetic data, the existing `dev-ai` profile and no provider credentials. Keep the detailed metamodel material one link away.
- [x] Include a short walkthrough and an automated counterpart. Show two editors in one workspace and an unrelated second workspace. Have the mock count requests without retaining prompt content outside the test.

| Visitor action | Expected evidence |
| --- | --- |
| Request a shared draft with one required grant missing | Clear denial, zero mock calls |
| Grant consent and preview | Final text, known-name replacements, remaining free text and destination are visible |
| Withdraw consent before sending | Execution refused, zero mock calls |
| Grant again, get a fresh preview and send | Exactly one mock call, original note unchanged |
| Explicitly save the draft | Revision increases once and the decision record shows the save |
| Look from the second workspace | No access through list, search, update, trash, AI or export |

- [x] Add this flow to CI with real PostgreSQL roles and the mock. Exercise the browser's conflict and draft recovery behavior. Test both a fresh install and an upgrade from baseline migrations (`core_0001` and `starter_0001`), including an old encrypted note and trash entry.
- [x] Match README claims to the checks actually run. Explain where provider credentials are isolated, which examples run canaries, and which deployment guarantees require external evidence. Invite first-time contributors to try the walkthrough in [Contributing](../CONTRIBUTING.md).

## Release boundary

**First private review** after PR 1. Verify recovery and the test harness before changing data ownership. **Second review** after PR 6. Run the consent-withdrawal demo and inspect the captured request. **Public candidate** after PR 9, with regression tests passing and the ownership policy approved.

**Defer** distributed budget and replay coordination, automated key rotation, general-purpose sensitive-data detection, provider certification, external identity integrations and additional product editions. Revisit these only if they become part of the starter's supported use case.
