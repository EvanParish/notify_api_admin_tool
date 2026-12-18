# Copilot Instructions

## Git & Version Control

**Only commit when the user explicitly asks you to.** Otherwise, after making changes, present a summary of what was modified so the user can review and commit themselves, and suggest a commit message in the format below. When asked to commit, use the format below, keep one logical change per commit, and run the tests and linting first. Only push when the user explicitly asks you to.

### Commit messages: Conventional Commits

Every commit on `main` must follow [Conventional Commits](https://www.conventionalcommits.org/). `CHANGELOG.md` is generated from them (git-cliff, configured under `[tool.git-cliff]` in `pyproject.toml`), and non-conforming commits are left out of it.

```text
<type>(<optional scope>)<optional !>: <description>
```

- Write the description as a lowercase, imperative summary for the team: `feat(services): show the SMS sender count`, not `feat: update services.py`. It becomes a changelog bullet.
- Scope is optional. Use the page or module name (`services`, `api-keys`, `sync`, `export`, `docker`).
- Choose the type by what users see, because it decides both the changelog section and the version bump:

| Type | Use for | Changelog section | Bump |
|------|---------|-------------------|------|
| `feat` | New user-facing capability | Added | minor |
| `fix` | Bug fix | Fixed | patch |
| `fix(security)` | Security fix | Security | patch |
| `perf` | Faster, same behaviour | Changed | patch |
| `build` | Dependencies, Dockerfile, packaging | Changed | patch |
| `revert` | Reverting a previous commit | Reverted | patch |
| `docs` | Documentation only | Documentation | patch |
| `refactor`, `test`, `style`, `ci`, `chore` | Internal only | *(omitted)* | patch |

- **Breaking changes** (a renamed or removed env var, a schema change that needs a manual step, a removed page) need `!` after the type/scope, e.g. `feat(config)!: rename API_HOSTS to API_PUBLIC_HOSTS`, plus a `BREAKING CHANGE: <what to do>` footer. They bump the major version.
- Keep one logical change per commit, so each changelog bullet describes one thing.
- `chore(release): vX.Y.Z` is reserved for release commits.

### Versioning & releases

- Semantic Versioning. The version lives only in `pyproject.toml` (`[project] version`); `app/version.py` reads it at runtime. Never hard-code it elsewhere.
- Do not edit the version or `CHANGELOG.md` as part of a feature change. `scripts/release.sh` bumps the version and generates the changelog section at release time; the user then reviews it, commits, tags `vX.Y.Z`, and pushes.
- Pushing a `vX.Y.Z` tag runs `.github/workflows/release.yml`: lint and tests at 100% coverage, a check that the tag, `pyproject.toml`, and `CHANGELOG.md` agree, a multi-arch image pushed to `ghcr.io/evanparish/notify_api_admin_tool`, then a GitHub Release whose notes are that version's changelog section. There is no other CI, so run the checks locally.
- `tests/test_version.py` fails if the newest `CHANGELOG.md` section doesn't match the `pyproject.toml` version, or if the Dockerfile stops copying either file.

## Security

`.env`, `data/` (SQLite cache and `data/send_response/` artifacts with plaintext recipients), `.nicegui/`, and `htmlcov/` are gitignored. Never print, log, or commit secrets (`MASTER_KEY`, API secrets, credentials) or the contents of `data/`.

## Build & Run

```bash
# Install dependencies
uv sync  # exact versions from uv.lock (add --no-dev to skip test tools)

# Run the app (NiceGUI web UI on port 8080)
uv run python main.py

# Run with Docker (builds from source and bind-mounts app/ for development)
docker compose up --build

# Run a published release image from GHCR (no checkout needed besides this file and .env)
docker compose -f docker-compose.ghcr.yml up -d

# Prepare a release (see Versioning & releases above)
scripts/release.sh
```

## Testing

Testing must be run before and after making changes to ensure everything is working correctly. 
Add tests for new features and bug fixes, and run the full test suite to catch any regressions.
After each change, ensure test coverage is at 100% to maintain confidence in the codebase.

Commands assume `uv run` (or an activated `.venv`).

```bash
# Run all tests
uv run python -m pytest tests/

# Run a single test file
uv run python -m pytest tests/test_utils.py -v

# Run a single test function
uv run python -m pytest tests/test_utils.py::test_extract_placeholders_empty -v

# Run tests matching a pattern
uv run python -m pytest tests/ -k "encryption" -v

# Run with coverage
uv run python -m pytest tests/ --cov=app --cov-report=term-missing --cov-fail-under=100
```

pytest is configured in `pyproject.toml` (`[tool.pytest.ini_options]`) with `asyncio_mode = auto` — async test functions are collected automatically without needing `@pytest.mark.asyncio`.

**Warnings are errors.** `filterwarnings = ["error"]` makes any warning fail the run, so the suite must stay warning-free. Fix the cause rather than ignoring it; if a warning truly can't be fixed in this repo (e.g. it comes from a dependency), add a narrowly scoped `ignore::` entry below `error` with a comment explaining why.

## Linting

Linting is configured with Ruff in `pyproject.toml` (`[tool.ruff]`: line length 120; rules `E4`, `E7`, `E9`, `F`, plus `I` for import sorting and `UP` for modern syntax; target version inferred from `requires-python`). Run the following commands to check for linting errors and automatically fix them:

```bash
uv run ruff check .
uv run ruff format .
```

## Python Version & Style

This repo requires Python 3.13 (`requires-python = ">=3.13,<3.14"`). Use modern syntax: `list[str] | None` and `str | None` rather than `Optional[List[str]]` / `Optional[str]`. Ruff's `UP` rules enforce this, and `ruff check --fix` rewrites old-style annotations.

## Architecture

This is an admin dashboard for the [VA Notification API](https://github.com/department-of-veterans-affairs/notification-api). It provides a NiceGUI web UI for managing services, templates, API keys, users, providers, and sending test notifications across multiple VA environments (dev, perf, staging, prod).

### Core layers

- **`main.py`** — Application entry point: CSS/JS head HTML, imports `app.ui.pages` to register routes, and calls `ui.run()`.
- **`app/ui/pages/`** — All page modules. Each file contains one `@ui.page` route:
  - `dashboard.py` — Dashboard with metrics (`/`)
  - `services.py` — Services page with search and "has all permissions" filters (`/services`)
  - `templates.py` — Templates page with search/type/service filters and a dialog to add, change, or remove a template's communication item (`/templates`). `update_template_communication_item` posts a body holding ONLY `communication_item_id`: notification-api drops other changes when `reply_to` is present and rejects `created_by`. Every real change creates a new template version. A Provider column shows the provider that will actually send, in notification-api's resolution order: the template's `provider_id`, else the service's `email_provider_id`/`sms_provider_id` (shown as `Service: <name>`), else `None (sends fail)` because the API raises `InvalidProviderException`; inactive providers are flagged. The Manage Provider dialog posts a body holding ONLY `provider_id` and lists only active providers of the template's type, which is what the API validates. Before every provider save the dialog re-reads the service live (`get_service`) and writes it to the cache with `upsert_services`. Removing a template's provider is refused when that live service has no provider for the template's type. The save is treated as unconfirmed unless the response echoes the new `provider_id`. Also hosts the Copy Templates dialog (logic in `template_copy_helpers.py`): pick → Preview (live reads, no writes) → type the exact target service name → Copy. Execute is refused if the selection changed since the preview
  - `users.py` — Users page with search/state filters (`/users`)
  - `sms_senders.py` — SMS Senders page (`/sms-senders`)
  - `provider_details.py` — Provider Details page (`/provider-details`)
  - `comm_items.py` — Communication Items page with search filter and create dialog (`/communication-items`). Creating requires a confirmation checkbox in protected environments, and `create_communication_item` is deliberately not wrapped in `@http_retry` (a retried POST after a lost 201 would hit the unique constraints and report a false failure)
  - `inbound_numbers.py` — Inbound Numbers page (`/inbound-numbers`)
  - `service_callbacks.py` — Service Callbacks page (`/service-callbacks`)
  - `api_keys.py` — API Keys page with create/revoke dialogs (`/api-keys`)
  - `api_key_service.py` — API Key Email Generator (`/api-key-service`)
  - `send.py` — Send Notification page (`/send`)
  - `bulk_send.py` — Bulk Send Notification page (`/bulk-send`)
  - `settings_page.py` — Settings page with URL/auth/key forms (`/settings`)
  - `changelog.py` — What's New page rendering `CHANGELOG.md` release notes (`/changelog`, `shell.CHANGELOG_ROUTE`)
  - `__init__.py` — Imports all page modules to trigger `@ui.page` registration
- **`app/ui/state.py`** — Application state globals (`config`, `encryption`, `state`), `AppState` dataclass, `build_api_client()`, auth helpers, startup/shutdown handlers. On startup, runs `check_required_paths_writable()` (fails fast with a readable message if the database, artifact, or NiceGUI storage directories are not writable) and `migrate_plaintext_users_to_encrypted` to ensure any legacy plaintext user identity rows are encrypted before use. Also broadcasts sync progress to every connected tab (`register_progress_widgets`, `push_progress`) and exposes `is_env_protected()` for production confirmation tiers.
- **`app/ui/helpers.py`** — Reusable UI utilities: `metric_card`, `make_sortable`, `add_row_numbers` (the "#" column every data table gets; excluded from CSV export), copyable slots, formatting functions, `parse_recipients`, and CSV export. `add_export_button(rows, columns, filename, export_rows=..., table_ref=..., sensitive_notice=...)` exports full DB records (`model_to_export_dict`) lazily, in the table's current sort order (`table_sort_order`), with a confirmation dialog for PII. Secret columns are stripped by `EXPORT_DENYLIST_COLUMNS`/`EXPORT_DENYLIST_PATTERN`; `tests/test_main.py::EXPORT_COLUMN_REVIEW` must classify every model column, so adding a column fails tests until it is reviewed. Cells are single-line escaped (`escape_csv_text`/`unescape_csv_text`) and formula-injection guarded. CSV format details are in `README.md`.
- **`app/ui/email_helpers.py`** — Email rotation constants and `_build_key_email()` for API key email generation.
- **`app/ui/callback_helpers.py`** — Pure helpers for service callback validation, payload building, and status-control state. Imports no NiceGUI, so it is directly unit-testable. Mirrors notification-api's callback type, channel, and completed-notification-status constants. Re-exports `extract_error_message`/`format_http_error` from `http_errors.py` for back-compat with existing callers.
- **`app/ui/http_errors.py`** — Normalization of notification-api HTTP error bodies into readable strings: `extract_error_message()` and `format_http_error()`. Imports no NiceGUI, so it is directly unit-testable and usable from other pure helper modules. Collapses the API's four distinct error body shapes (jsonschema, marshmallow, conflict, generic) into one message, and redacts any message mentioning a name in `SENSITIVE_ERROR_FIELDS` (`bearer_token`, `api_key`, `secret`, `password`, `token`, `authorization`, `auth_parameter`) so a rejected credential echoed back by a validation error never reaches `ui.notify` or the log file. Over-redaction is deliberate; the tuple is ordered most-specific-first so `bearer_token` is not reported as the vaguer `token`.
- **`app/ui/artifacts.py`** — Timestamped JSON artifact persistence: `write_json_artifact()` and `rewrite_json_artifact()`. Imports no NiceGUI, so it is directly unit-testable and usable from other pure helper modules. `helpers.write_send_results()` delegates here. `rewrite_json_artifact()` replaces a record atomically (temp file in the same directory, then `os.replace`) so audit records written before a risky API call survive a failure mid-rewrite. Both writers produce 0600 files in a 0700 directory — `data/send_response/` holds plaintext recipient addresses and personalisation payloads. The directory is `chmod`ed explicitly because `makedirs(exist_ok=True)` will not tighten a pre-existing 0755 one, and the file is created `O_EXCL` so a same-microsecond collision raises instead of truncating an audit record.
- **`app/ui/permission_helpers.py`** — Pure helpers for service permission editing: environment risk classification, diffing, confirmation tiers, and audit records. Imports no NiceGUI, so it is directly unit-testable; it uses `artifacts.py` for persistence for the same reason. Everything follows from one fact: `POST /service/{id}` REPLACES a service's entire permission set, so `build_permission_options()` returns the UNION of `KNOWN_PERMISSION_LABELS` and the live read — an unrecognized value renders enabled and flagged rather than hidden, so it can never be silently dropped. `is_protected_environment(env_name, non_production_environments)` treats any environment NOT on the configured non-production allowlist (`AppConfig.non_production_environments`, from `NON_PRODUCTION_ENVIRONMENTS`) as production — including a blank or unknown name — so tunnels and newly added environments fail closed. Production-ness is DECLARED, never inferred from a URL: engineers reach GovCloud production through SSH/`kubectl port-forward`/SSM tunnels, so the production API answers on `localhost` and no hostname check can tell it apart from local dev. Matching is exact after trimming and lowercasing. `normalize_permissions(values, *, strict=False)` raises on a non-string element when `strict=True`; read paths (`build_permission_options`, `permissions_equal`) use it, because a silently filtered value is deleted by the replace-everything POST with no diff entry and no acknowledgement.
- **`app/ui/template_copy_helpers.py`** — Pure helpers (no NiceGUI) for copying templates from one service to another within ONE dev or staging environment; a port of the vanotify-team `copy_templates.py` script. Copying in perf/prod would bypass portal template promotion, so `copy_block_reason(env, api, non_production_environments)` requires all three: the name is in the hard-coded `COPY_ALLOWED_HOSTS` (dev/development/staging/stage — deliberately not configurable), the name is not protected, and the client that sends the requests targets an https dev/staging host (parsed with `httpx.URL`, the parser that issues them; `localhost` is refused because tunnelled production answers there). `copy_templates` sends only `COPY_FIELDS`, skips archived/hidden/non-email-sms/permission-less/case-insensitive name clashes, redacts copies of redacted sources (a failed redact is reported `CREATED BUT NOT REDACTED`), continues past HTTP errors, and stops the batch on transport errors. `execute_copy` writes an audit record (old id → new id) to `data/template_copies/` before the first request and atomically rewrites it after each template. The API client's `create_template`/`redact_template` send the Basic Auth username as `created_by` (it is the platform admin's user id); `create_template` uses `@http_retry_connect_only` because a retried create can duplicate.
- **`app/utils.py`** — General-purpose utility functions.
- **`app/version.py`** — `get_version()` reads `[project] version` from `pyproject.toml` (the project isn't installed, so `importlib.metadata` can't see it) and `get_release_notes()` returns `CHANGELOG.md` from the first `## ` heading. Both are cached and fall back to `"unknown"` / `""` instead of raising. The Dockerfile copies both files into the image.
- **`app/ui/shell.py`** — Monkey-patches for NiceGUI edge cases, theme helpers, and `build_shell()` sidebar/header builder. `NAV_SECTIONS` is the single source of truth for sidebar links and browser tab titles (`PAGE_TITLES`); a new page needs an entry there. The header shows the running version, linked to the What's New page.
- **`app/ui/sync_handlers.py`** — Generic `handle_entity_sync()` and `handle_full_sync()` that consolidate all sync dispatch.
- **`app/api_client.py`** — `NotificationAPI` base class with `HttpNotificationAPI` (real) and `MockNotificationAPI` (dev/test) implementations. HTTP client uses `httpx`. Notification sending uses JWT auth (HS256, signed with service API secret).
- **`app/sync.py`** — `SyncManager` pulls data from the remote API into the local SQLite cache. Accepts an `EncryptionManager` and passes it through to user sync. Uses `asyncio.Semaphore` for concurrency control. Syncs per-environment. Delegates all DB writes to `repository.py` upsert functions. `SyncProgress` counts completed work units and pushes throttled updates that drive the header progress bar.
- **`app/models.py`** — SQLAlchemy ORM models. Most entities use composite keys of `(id, environment)` to store data from multiple environments in one database.
- **`app/repository.py`** — Async CRUD functions using `get_session()` context manager. Includes bulk `upsert_*` functions for sync and `list_service_ids()`. Archived records (names starting with `_archive`) are filtered out automatically. Entity list functions (templates, API keys, SMS senders, inbound numbers, service callbacks) also exclude rows belonging to archived services via the `_active_service_ids()` subquery. `upsert_users` requires an `EncryptionManager` and stores `name`/`email_address` encrypted at rest, and deletes cached users for that environment that the remote list no longer contains (so `HttpNotificationAPI.get_users` raises on an unrecognized or paginated response rather than returning a partial list); `list_users` decrypts them on read. `migrate_plaintext_users_to_encrypted` backfills any legacy plaintext rows idempotently. `delete_service_callback(callback_id, environment) -> bool` removes a cached callback and reports whether a row existed; `prune_service_callbacks(service_id, environment, keep_ids) -> int` removes cached callbacks the remote API no longer returns and reports the row count. `update_template_communication_item(template_id, environment, communication_item_id, version=None) -> bool` sets or clears (None) a cached template's communication item. `update_template_provider(template_id, environment, provider_id, version=None) -> bool` does the same for `provider_id`. `count_sms_senders_by_service(environment) -> dict[(service_id, environment), int]` backs the Services table "SMS Senders" column; unlike `list_sms_senders`, it excludes senders by the `archived` boolean, not the `_archive` name prefix.
- **`app/db.py`** — Async SQLAlchemy engine setup with `aiosqlite`. Module-level globals `engine` and `SessionLocal` are initialized via `init_engine()`.
- **`app/crypto.py`** — `EncryptionManager` uses Fernet encryption with PBKDF2-derived key from `MASTER_KEY` env var. Accepts a `SaltProvider` protocol for salt storage (decoupled from DB). `DbSaltProvider` in `repository.py` provides the DB-backed implementation.
- **`app/config.py`** — Pydantic `AppConfig` loaded from environment variables via `python-dotenv`.

### Multi-environment design

The app manages data across multiple VA API environments simultaneously. Most models include an `environment` column as part of their composite primary key. The `SyncManager` is instantiated per-environment, and the UI allows switching which environment to view/sync.

### Authentication model

Two auth layers exist:
1. **Basic Auth** — For admin API calls (listing services, templates, etc.). Credentials stored encrypted in the `settings` table.
2. **JWT Bearer** — For sending notifications. Signed with a service's API secret from `local_api_keys`. Secrets are Fernet-encrypted at rest.

User identity fields (`users.name`, `users.email_address`) are also Fernet-encrypted at rest and decrypted at runtime for display/search/export.

## Key Conventions

- **Async everywhere**: All database and API operations are async. Tests use `asyncio_mode = auto`.
- **Database isolation in tests**: The `conftest.py` `isolate_database` fixture automatically gives each test its own temporary SQLite database by swapping the module-level `db.engine` and `db.SessionLocal`. Use the `initialized_db` fixture when tests need tables created. A test that calls `init_engine()` itself must `await db.engine.dispose()` before restoring the original engine; `isolate_database` fails any test that leaves an aiosqlite connection open.
- **Environment variables**: Configured via `.env` file (see `.env.example`). `MASTER_KEY` is required. `USE_MOCK_API=true` enables the mock client for development without a live API.
- **`API_PUBLIC_HOSTS`**: JSON dict mapping environment names to base URLs (e.g., `{"dev": "http://localhost:6011", "staging": "https://staging-api.va.gov/vanotify"}`).
- **Keep docs in sync**: When adding, removing, or renaming pages, repository functions, or models, update this file's Architecture section to reflect the change.
- **Release tooling**: `scripts/release.sh` (release prep), `.github/workflows/release.yml` (publish), `docker-compose.ghcr.yml` (run a published image). The release process for humans is in `README.md` under "Releases".
- **Further docs**: `docs/architecture.md` (system design), `docs/database_migrations.md` (schema migrations), and `tests/README.md` (test fixtures and UI page test helpers).
