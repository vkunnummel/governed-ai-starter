# Starter Reference Edition (`editions/starter/`)

Minimal **Workspace Notes** M1 edition (~350 lines of backend Python) demonstrating how to build a domain application on top of `governed_core` and `governed_metamodel` without touching core code.

---

## What It Demonstrates

| File | Pattern Shown |
| --- | --- |
| `rules.py` | Role mapping (`owner` → `OWNER`, `editor` → `MANAGER`, `managed` → `MANAGED` read-only), edition permissions (`manage_notes`, `use_assistant`), and workspace caps (`Limits`, `MAX_NOTES_PER_GROUP=1000`). |
| `catalogue.py` | Declaring an encrypted tenant `TableSpec` (`notes`: `title`, `body`, `tags` encrypted with AES-256-GCM + AAD). |
| `migrations/0001_starter_notes.py` | Edition Alembic branch (`starter_0001`, `depends_on="core_0001"`) enabling `FORCE ROW LEVEL SECURITY` and least-privilege `app_runtime` grants. |
| `notes/db.py` & `notes/routes.py` | Tenant-scoped encrypted CRUD, atomic `FOR UPDATE` note cap enforcement on create and trash restore, 7-day trash snapshots, decrypted search, and GDPR ZIP export collector. |
| `assistant/pipelines.py` & `routes.py` | Style B `ASSISTANT` (`Authority.DRAFT`) pipeline: `scrub_member_names` → `PREVIEW_BEFORE_SEND` → `scrub_override_prompt` → `AIStep` (`ActionItemsDraft`) → `DRAFT_APPROVAL` (zero DB writes). |
| `edition.py` | Single `Edition(...)` registration including Seam B `_resolve_entity` (mapping `private` → `personal`, `shared` → all workspace members so any `MANAGED` member triggers `restricted` floor-lock, and `restricted` → floor-locked with co-editor consent). |
| `main.py` | Composition root (`os.umask(0o077)`, `load_secret_files()`, `governed_core.app.create_app`). |
| `client/` | Zero-build, CSP-strict smoke client (`index.html`, `app.js`, `style.css`; zero `innerHTML`, zero inline scripts) covering workspace creation, sign-in, encrypted notes, consent/switch toggles, and AI preview → execute → human save. |

---

## Testing & Replacing With Your Domain

```bash
pytest tests/starter/test_starter_conformance.py
```

Follow [`docs/building-an-edition.md`](../../docs/building-an-edition.md) to copy `editions/starter` and instantiate your own domain edition.
