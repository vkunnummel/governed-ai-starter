# Starter Reference Edition (`editions/starter/`)

The **Workspace Notes** M1 edition demonstrates how to build a domain application on top of `governed_core` and `governed_metamodel` without touching core code.

---

## What It Demonstrates

| File | Pattern Shown |
| --- | --- |
| `rules.py` | Role mapping (`owner` → `OWNER`, `editor` → `MANAGER`, `managed` → `MANAGED` read-only), edition permissions (`manage_notes`, `use_assistant`), and workspace caps (`Limits`, `MAX_NOTES_PER_GROUP=1000`). |
| `catalogue.py` | Declaring an encrypted tenant `TableSpec` (`notes`: `title`, `body`, `tags` encrypted with AES-256-GCM + AAD). |
| `migrations/0001_starter_notes.py` | Edition Alembic branch (`starter_0001`, `depends_on="core_0001"`) enabling `FORCE ROW LEVEL SECURITY` and least-privilege `app_runtime` grants. |
| `migrations/0002_note_revision.py` | Adds a positive revision to new and existing notes without changing encrypted content. |
| `migrations/0003_preserve_team_notes.py` & `notes/offboarding.py` | Prevents automatic note deletion when a member is purged. Handles one month of member recovery and explicit transfer of team notes. |
| `notes/db.py` & `notes/routes.py` | Tenant-scoped encrypted CRUD, atomic `FOR UPDATE` note cap enforcement on create and trash restore, 7-day trash snapshots, decrypted search, and GDPR ZIP export collector. |
| `assistant/pipelines.py` & `routes.py` | Style B `ASSISTANT` (`Authority.DRAFT`) pipeline: `scrub_member_names` → `PREVIEW_BEFORE_SEND` → `scrub_override_prompt` → `AIStep` (`ActionItemsDraft`) → `DRAFT_APPROVAL` (source note unchanged). |
| `edition.py` & `notes/consent.py` | Record encrypted consent history on save and check it before AI preview and execution. |
| `main.py` | Composition root (`os.umask(0o077)`, `load_secret_files()`, `governed_core.app.create_app`). |
| `client/` | Zero-build, CSP-strict smoke client (`index.html`, `app.js`, `style.css`; zero `innerHTML`, zero inline scripts) covering workspace creation, sign-in, encrypted notes, consent/switch toggles, and AI preview → execute → human save. |

---

## Saving notes and resolving conflicts

When upgrading, stop old writers, run `alembic upgrade heads` as the migration owner and start the updated app. Older writers cannot maintain consent history. Update the client at the same time and reload open tabs. Existing notes and older trash entries start at revision 1. Restoring a note that already had a revision advances it by one.

Every note returned by create, list, read or update includes `revision`. Send the revision you actually edited with the changed fields. For example, a **PATCH** to `/api/v1/notes/{id}` for a note read at revision 3 can use this body.

```json
{"revision": 3, "body": "Schedule the launch review."}
```

On success the response contains revision 4. A missing or invalid revision returns HTTP 422. If another editor saved first, an authorized writer receives HTTP 409 with code `note_conflict`. Fetch the latest note, keep the unsaved text, and let the writer reconcile both versions before submitting again. Retrying automatically with the latest revision could erase their teammate's work.

**Deleting a note** also requires the version the owner reviewed. For revision 3, send `DELETE /api/v1/notes/{id}?revision=3`. A missing or invalid revision returns HTTP 422. If a teammate has saved since then, the server returns HTTP 409 with `note_conflict` and leaves the note and trash untouched. Show the latest version and ask the owner to decide again.

To try this, open one shared note in two tabs. Generate a draft in the first tab and save an ordinary edit in the second. Return to the first tab and click **Approve and save**. Choose **Review latest with draft** to compose a new proposal, compare your previous text, and explicitly approve the result. Unsubmitted edits stay in the current page. Copy them before reloading or signing out.

The note body holds 6,000 Unicode code points. The assistant prompt has its own budget of 12,000 code points and 48,000 UTF-8 bytes of JSON string content after escaping. This leaves space for metadata in the default 64 KiB AI request. Shorten an oversized preview before generating. If a draft would overflow a note, edit the proposal or use **Copy draft**.

## Reviewing an AI request

**Known-name redaction** replaces recognized member and workspace names. For a member named Casey in workspace Demo, `Casey at Demo, person@example.org` becomes `[MEMBER] at [WORKSPACE], person@example.org`. Check for remaining personal details before sending. The API can enforce a preview and an explicit approval flag, but it cannot verify that a person read the preview.

Use the following steps under `/api/v1/notes/{id}/assistant/actions/`.

1. POST to `preview` without a body. Display `preview_text` and the selected destination from `destinations` using `preferred_backend_id`. Preview makes no model request.
2. After an edit or a destination change, **Review changes** posts the displayed `revision`, edited `prompt_text` and `preferred_backend_id` to `preview` again. Show the returned text, including any redaction, Unicode normalization and whitespace changes. A warning with a null `preview_ref` requires a correction before sending.
3. **Approve and send** posts `preview_ref`, `revision`, `preferred_backend_id`, `prompt_text` copied exactly from the latest `preview_text`, and `approve_send: true` to `execute`. The app checks access, consent and routing again. The provider receives this text inside the adapter's `<untrusted_input>` delimiters with separate task instructions.
4. Inspect the draft and edit the proposal. **Approve and save** submits a separate note update with the source revision.

Each preview reference expires after five minutes. The app binds it to the workspace, user, role, note revision, capability, sensitivity, policy, grants, workspace switch, final payload and selected destination. A change to these inputs can require a new preview. The app consumes the reference atomically before contacting the AI service. After a timeout, review again before retrying because the previous request may have reached the provider.

Migration `starter_0005` adds `ai_previews` with tenant row security. It holds a workspace ID, a keyed digest and an expiry time. It stores neither the raw prompt nor the reference. The hourly cleanup removes unused expired entries.

### Consent status and changes

**Unknown** means the browser could not confirm the current setting. An existing grant may still be active. Choose **Retry consent** to read it again or **Withdraw consent** to explicitly request withdrawal. Check for **My consent: OFF** before relying on the change. Workspace AI has separate retry and disable controls.

Changing either setting keeps open edits, prompts, draft proposals and conflict history on the page. A pending send needs a fresh review after a change. Withdrawal blocks new authorizations. A request already dispatched may still finish.

### Consent renewal

Migration `core_0002` distinguishes old client-supplied policy versions from server-issued grants. After upgrading, every required participant must opt in again. The server assigns the current policy version (`review-v2`) on `PUT /api/v1/me/ai-consent`. Omit `policy_version` from the request. Bump `POLICY_VERSION` in `governed_core.ai.consents` when the terms of processing change materially. Previous grants then appear off and cannot authorize new requests. A renewed grant still requires a fresh preview.

## Reviewing decisions and exporting data

Open **Export data** and leave **Activity only** selected to review events without downloading note contents or the member directory. Confirm your passphrase and choose **Download ZIP**. In `data.json`, filter `activity_log` by `request_id`. The workspace owner sees all retained activity. Editors see only their own events. Managed accounts cannot export. Treat both ZIP formats as private because they contain identifiers.

| Event | What it establishes |
| --- | --- |
| `switch_updated`, `ai_consent_updated` | `scope` and `enabled` record the new setting. A consent event also records the policy version and whether non-regional processing was permitted. |
| `ai_consent_removed` | Removing a member cleared a consent record. The actor is the administrator who removed the member. |
| `ai_preview_denied`, `ai_execute_denied` | The request stopped before dispatch. Look at `reason`, such as `assistant_off`, `subject_consent_missing` or `preview_required`. |
| `ai_preview_allowed` | The app issued a reviewable preview. This step makes no model request. |
| `ai_send_allowed` | The app consumed a matching preview and authorized one request for the named backend. |
| `ai_execution_failed` | The app could not complete generation. A timeout can leave the provider outcome unknown. |
| `ai_draft_generated` | The app received and validated a draft. The note is still unchanged. |
| `ai_draft_saved` | A linked update to the note committed. The editor may have changed the proposed text. |
| `data_exported` | The server generated a ZIP of the indicated scope. This event appears in subsequent exports and cannot confirm delivery to a device. |

For a concrete check, revoke AI consent and try **Suggest action items**. Restore consent, preview again and choose **Approve and send**. Look for a denial followed by a successful preview. The send and generation events share the AI service's signed request ID. After **Approve and save**, a new export will show a save with that ID. The owner's `basis_ids` link a decision to the available switch and consent events, plus the consumed preview for an approved send. Match each ID to the corresponding event's `id`. Editors receive no such links.

### API and retention

- Request a ZIP with `POST /api/v1/group/export?scope=activity` and the passphrase in the JSON body. The API default `scope=workspace` includes the active member directory, workspace switches, your own consent settings and notes you can see. The browser defaults to the smaller activity export. Both require `export_data`.
- Fetch the returned `download_url` with the same session and five-minute, single-use cookie. The scope is bound to the cookie. A failed build consumes the cookie and records no success. Request a new one to try again.
- `manifest.json` describes the snapshot, included scopes, counts, retention and inclusive oldest and newest activity timestamps. An empty history has null endpoints. The server reads one PostgreSQL repeatable-read snapshot and fetches activity in pages ordered by timestamp and ID, newest first. It includes every retained event in scope.
- For a draft save, include the `request_id` from `execute` as `draft_request_id` in the note PATCH with the proposed `body` and current `revision`. The app checks the same workspace, actor and note and accepts the ID once. A revision conflict preserves the ID for a reviewed retry. A mismatched, expired or reused ID returns HTTP 409 and rolls back the edit. Ordinary edits omit this field. The log cannot infer a draft save from pasted text or prove how much of a draft the editor kept.
- Upgrade with `alembic upgrade heads` before starting the updated app. Migration `core_0003` adds structured metadata to the append-only, tenant-scoped activity log. Historical events remain as recorded. Links can be absent for earlier settings or pruned events. Authentication failures and malformed requests rejected before the assistant handler are outside this history.
- The current consent record includes the latest decision, even after withdrawal. It is replaced on the next change and deleted on member removal or workspace deletion. Consent events have their own activity retention window. The hourly cleanup prunes events after the region's retention window (365 days by default). Check `GET /api/v1/privacy` for the configured value. The log stores no note text, raw note IDs, prompts, draft text, preview references or credentials. A keyed digest binds a generated draft to a note for the save check and is excluded from exports. Deleting the workspace removes the history.

## Member recovery

The workspace owner can remove and restore members through the API. Removal immediately revokes sessions, export tokens and AI consent. The former member's private notes stay private. Even the workspace owner cannot read them.

| Action | Owner request |
| --- | --- |
| Remove a member | `DELETE /api/v1/members/{id}` |
| Check the deadline and number of shared and restricted notes awaiting transfer | `GET /api/v1/members/removed` |
| Restore access before `recover_until` | `POST /api/v1/members/{id}/restore` |
| Transfer all shared and restricted notes to an active owner or editor in the same workspace | `POST /api/v1/members/{id}/reassign-notes` with `{"recipient_id":"<member UUID>"}` |

**Recovery lasts one calendar month in UTC.** For example, a member removed on January 31 at noon can be restored until February 28 at noon, or February 29 in a leap year. They must sign in again and renew AI consent. Restoring a member gives them access to their private notes again. It leaves any completed transfers in place.

**After the deadline**, restoration closes immediately. The next successful hourly cleanup permanently deletes the private notes without putting them in trash. If team notes still need a recipient, the disabled member record remains until a cleanup after transfer. Shared and restricted notes retain their visibility. Each transfer increments the revision and keeps both owners in the consent history. Transferring a note never grants AI permission.

Ordinary note deletion still uses seven-day trash. Only the original author can see or restore a private trash item. Only the current note owner can change a note's visibility.

## Whose consent is required

Suppose Alex and Sam share a workspace. Alex saves a shared note while Sam is a member. After Sam leaves, AI is blocked on that note, even after the month of recovery ends. Alex can still use AI on a new note with the required current grants. Restoring Sam and renewing consent can make the earlier note eligible again.

Each save adds people according to the note's visibility. A later change of visibility cannot remove a prior participant or lower a recorded sensitivity level.

| Visibility on save | People added | Minimum sensitivity |
| --- | --- | --- |
| Private | Note owner | Personal |
| Shared | All active members | Shared, or restricted when a managed member is present |
| Restricted | Active workspace owner and editors | Restricted |

Joining as an editor gives access according to visibility. The new editor joins the consent history at the next applicable save. Managed readers cannot use AI or grant consent. A managed reader of a shared note raises its sensitivity to restricted even if they joined after the latest save.

The workspace switch must be on. Preview and generation each check live grants from the person requesting AI and every recorded participant who can grant consent. Removal revokes consent. If a recorded member is absent or the history is unknown, both endpoints return HTTP 403 with `consent_review_required` without identifying anyone. A different account with the same username cannot substitute for the original member.

**Upgrade impact.** Migration `starter_0004` adds encrypted `consent_history`. It stores member IDs and sensitivity levels with the note, including through trash and restoration. IDs remain with surviving notes after a member is purged. The history contains no grants or copies of note text. Notes and trash entries from earlier versions remain usable for ordinary work. Their history cannot be reconstructed, so AI stays disabled on them even after an edit.

Membership is a conservative approximation. It cannot identify everyone mentioned in free text. Check the preview for personal information before sending.

## Testing & Replacing With Your Domain

```bash
pytest tests/starter
```

Follow [`docs/building-an-edition.md`](../../docs/building-an-edition.md) to copy `editions/starter` and instantiate your own domain edition.
