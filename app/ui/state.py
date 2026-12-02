"""Application state, globals, and auth/sync helpers.

This module owns the canonical instances of ``config``, ``encryption``,
``state``, and ``_active_api_clients``.  Other modules should import them
via the module reference (``from app.ui import state as _st``) so that
test patching on ``app.ui.state.config`` etc. is visible everywhere.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from nicegui import Client, app, context, ui

from app.api_client import HttpNotificationAPI, MockNotificationAPI, NotificationAPI
from app.config import AppConfig, _remap_host, load_config
from app.crypto import EncryptionManager
from app.db import create_all, dispose_engine, init_engine
from app.repository import (
    DbSaltProvider,
    get_secure_setting,
    get_setting,
    migrate_plaintext_users_to_encrypted,
    set_setting,
)
from app.ui.artifacts import SEND_RESULTS_DIR, describe_unwritable_paths
from app.ui.permission_helpers import PERMISSION_CHANGES_DIR, is_protected_environment
from app.ui.template_copy_helpers import TEMPLATE_COPIES_DIR

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Page timeout
# ---------------------------------------------------------------------------
PAGE_RESPONSE_TIMEOUT: float = 10.0


# ---------------------------------------------------------------------------
# AppState
# ---------------------------------------------------------------------------
@dataclass
class AppState:
    environment: str
    view_environments: list[str] = field(default_factory=list)
    api_status: str = "unknown"
    sync_message: str = ""
    dev_only_mode: bool = True
    enabled_sync_environments: set = None

    def __post_init__(self):
        if self.enabled_sync_environments is None:
            self.enabled_sync_environments = {"dev"}
        if not self.view_environments:
            self.view_environments = []  # empty means "all"


# ---------------------------------------------------------------------------
# Module-level globals (canonical location)
# ---------------------------------------------------------------------------
config: AppConfig = load_config()
encryption: EncryptionManager = EncryptionManager(config.master_key, salt_provider=DbSaltProvider())


def _default_sync_environments() -> set:
    """All configured environments except 'local' are enabled for sync by default."""
    return {env for env in config.api_hosts if env != "local"}


state: AppState = AppState(
    environment=next(iter(config.api_hosts.keys()), "dev"),
    enabled_sync_environments=_default_sync_environments(),
)
service_search_query: str = ""
_active_api_clients: list[NotificationAPI] = []


# ---------------------------------------------------------------------------
# Database init (skipped during pytest)
# ---------------------------------------------------------------------------
if not os.getenv("PYTEST_CURRENT_TEST"):
    init_engine(config.database_path)  # pragma: no cover


# ---------------------------------------------------------------------------
# Startup / shutdown
# ---------------------------------------------------------------------------
def required_writable_paths() -> list[str]:
    """Directories the app must be able to create files in, or it cannot function.

    The NiceGUI storage directory is included because it is created relative to the
    working directory by default, which in the container is the root-owned ``/app``.
    """
    return [
        os.path.dirname(os.path.abspath(config.database_path)),
        PERMISSION_CHANGES_DIR,
        TEMPLATE_COPIES_DIR,
        SEND_RESULTS_DIR,
        os.environ.get("NICEGUI_STORAGE_PATH", ".nicegui"),
    ]


def check_required_paths_writable() -> None:
    """Fail fast, and legibly, when a required directory is not writable.

    Without this the same condition surfaces later as a ``PermissionError`` from SQLite
    or NiceGUI internals, minutes into a session and nowhere near its cause.
    """
    problems = describe_unwritable_paths(required_writable_paths())
    if not problems:
        return
    detail = "\n".join(f"  - {p}" for p in problems)
    raise RuntimeError(
        "Required directories are not writable:\n"
        f"{detail}\n"
        "If you run this in Docker, the Docker daemon creates a missing bind-mount "
        "source as root, and an earlier container may have run as root. Fix ownership "
        "on the host with:\n"
        "  sudo chown -R $(id -u):$(id -g) data/\n"
        "and set APP_UID/APP_GID in .env if your user is not 1000."
    )


async def startup() -> None:
    check_required_paths_writable()
    await create_all()
    await ensure_default_hosts()
    await migrate_plaintext_users_to_encrypted(encryption=encryption)


# Registered by call rather than as a decorator: app.on_startup returns None, so
# `@app.on_startup` rebinds the module-level name to None. NiceGUI still runs the handler,
# but nothing can reference it afterwards -- which is why the startup sequence had no test.
app.on_startup(startup)


@app.on_shutdown
async def shutdown() -> None:
    for c in _active_api_clients:
        await c.aclose()
    _active_api_clients.clear()
    await dispose_engine()


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------
async def ensure_default_hosts() -> None:
    for env, url in config.api_hosts.items():
        existing = await get_setting(f"base_url_{env}")
        if not existing:
            await set_setting(f"base_url_{env}", url)


async def get_raw_base_url(env: str) -> str | None:
    """Configured base URL for *env* BEFORE any CONTAINER_HOST remapping.

    No longer used for risk classification -- ``is_env_protected`` reads the declared
    non-production allowlist instead, because no URL can reveal that a tunnelled
    ``localhost`` is really GovCloud production. This is the value ``build_api_client``
    starts from, and the pre-remap distinction still matters there: ``config._remap_host``
    rewrites ``localhost``/``127.0.0.1`` to ``CONTAINER_HOST``, so the remap must be
    applied once, by the caller that actually opens the connection, and never baked into
    the stored setting.
    """
    return await get_setting(f"base_url_{env}") or config.api_hosts.get(env)


async def is_env_protected(env: str) -> bool:
    """True when *env* should be treated as production for confirmation purposes.

    Anything not on ``config.non_production_environments`` is production. Note this is
    keyed on the environment NAME, not its URL, so it holds for a tunnelled or
    port-forwarded production API.
    """
    return is_protected_environment(env, config.non_production_environments)


async def build_api_client(env: str) -> NotificationAPI:
    if config.use_mock_api:
        return MockNotificationAPI()
    base_url = await get_raw_base_url(env)
    if not base_url:
        raise RuntimeError(f"Base URL missing for environment {env}")
    if config.container_host:
        base_url = _remap_host(base_url, config.container_host)
    basic_user = await get_secure_setting(f"basic_username_{env}", encryption)
    basic_pass = await get_secure_setting(f"basic_password_{env}", encryption)
    client = HttpNotificationAPI(
        base_url=base_url,
        basic_username=basic_user,
        basic_password=basic_pass,
        timeout=config.request_timeout,
    )
    _active_api_clients.append(client)
    return client


async def has_admin_auth(env: str) -> bool:
    if config.use_mock_api or os.getenv("PYTEST_CURRENT_TEST"):
        return True
    basic_user = await get_secure_setting(f"basic_username_{env}", encryption)
    basic_pass = await get_secure_setting(f"basic_password_{env}", encryption)
    return bool(basic_user and basic_pass)


async def get_missing_credentials(env: str) -> list[str]:
    """Return list of missing credential fields for an environment."""
    if config.use_mock_api or os.getenv("PYTEST_CURRENT_TEST"):
        return []
    missing = []
    basic_user = await get_secure_setting(f"basic_username_{env}", encryption)
    basic_pass = await get_secure_setting(f"basic_password_{env}", encryption)
    if not basic_user:
        missing.append("username")
    if not basic_pass:
        missing.append("password")
    return missing


async def check_environments_credentials(
    environments: list[str],
) -> dict[str, list[str]]:
    """Check credentials for multiple environments.

    Returns a dict mapping environment names to lists of missing fields.
    Environments with no missing fields are omitted from the result.
    """
    missing_by_env: dict[str, list[str]] = {}
    for env in environments:
        missing = await get_missing_credentials(env)
        if missing:
            missing_by_env[env] = missing
    return missing_by_env


async def ensure_admin_auth(env: str, sync_label) -> bool:
    if await has_admin_auth(env):
        return True
    missing = await get_missing_credentials(env)
    if missing:
        fields = " and ".join(missing)
        message = f"Missing {fields} for {env}. Set credentials in Settings > Global Admin Auth."
    else:
        message = f"Missing admin auth for {env}. Set credentials in Settings > Global Admin Auth."
    sync_label.text = message
    safe_notify(message, color="warning")
    return False


def handle_unauthorized(sync_label, env: str) -> None:
    message = f"Unauthorized for {env}. Check Global Admin Auth settings."
    sync_label.text = message
    safe_notify(message, color="warning")


async def check_api_online(env: str) -> bool:
    """Check if the API for the given environment is reachable."""
    if config.use_mock_api:
        return True
    try:
        api = await build_api_client(env)
        return await api.healthcheck()
    except Exception:
        return False


async def refresh_status_badge(badge) -> None:
    # Show status for the first enabled sync environment
    envs = list(state.enabled_sync_environments)
    if not envs:
        badge.text = "No environments enabled"
        badge.props("color=gray")
        return
    env = envs[0]
    if config.use_mock_api:
        # Sample data, not a real API: "Online" here would hide that nothing is live.
        state.api_status = "mock"
        badge.text = "API Status: Mock"
        badge.props("color=orange")
        return
    if not await has_admin_auth(env):
        state.api_status = "auth missing"
        badge.text = "API Status: Auth Missing"
        badge.props("color=pink")
        return
    api = await build_api_client(env)
    ok = await api.healthcheck()
    state.api_status = "online" if ok else "offline"
    badge.text = f"API Status: {state.api_status.title()}"
    badge.props(f"color={'green' if ok else 'red'}")


def get_view_environments() -> list[str] | None:
    """Return selected environments for filtering, or None if all selected."""
    if not state.view_environments:
        return None  # empty list means "all"
    return state.view_environments


# Backwards compatibility alias
def get_view_environment() -> list[str] | None:
    return get_view_environments()


def safe_notify(message: str, color: str = "warning") -> None:
    try:
        ui.notify(message, color=color)
    except RuntimeError:
        logger.warning("UI notify skipped: %s", message)


# ---------------------------------------------------------------------------
# Sync progress broadcast
# ---------------------------------------------------------------------------
# A sync started in one tab mutates the shared local cache that every tab
# reads, so progress is broadcast to all connected clients rather than only
# the one that pressed the button. NiceGUI elements hold a reference to their
# own client, so updating them from outside that client's request context
# queues the change on that client's socket.
#
# ``ui.notify`` cannot be broadcast this way (it requires an active client
# context), so error toasts deliberately stay on the initiating tab.
_progress_widgets: dict[str, tuple] = {}


def register_progress_widgets(bar, label) -> None:
    """Register a client's progress bar and label for broadcast updates."""
    client = context.client
    client_id = client.id
    _progress_widgets[client_id] = (bar, label)
    # on_delete, not on_disconnect: since NiceGUI 3 on_disconnect fires on every transient
    # socket drop, which would silently stop progress updates for a tab that reconnects.
    client.on_delete(lambda: _progress_widgets.pop(client_id, None))


def clear_progress_widgets() -> None:
    _progress_widgets.clear()


def progress_widget_count() -> int:
    return len(_progress_widgets)


def _live_progress_widgets() -> list[tuple[str, tuple]]:
    """Registered widgets whose client still exists, sweeping the rest.

    ``on_delete`` is the primary cleanup; this sweep is a backstop against leaked
    entries. It deliberately keeps clients that are only *disconnected*: NiceGUI 3
    replays queued updates on reconnect, so dropping a tab during a transient socket
    drop would silently end its progress updates for the rest of the sync.
    """
    live = []
    for client_id, widgets in list(_progress_widgets.items()):
        if Client.instances.get(client_id) is None:
            _progress_widgets.pop(client_id, None)
            continue
        live.append((client_id, widgets))
    return live


def format_progress(done: int, total: int, message: str) -> str:
    return f"{message} - {done}/{total}" if total else message


async def push_progress(done: int, total: int, message: str) -> None:
    """Broadcast a sync progress update to every connected client."""
    text = format_progress(done, total, message)
    state.sync_message = text
    fraction = (done / total) if total else 0.0
    for client_id, (bar, label) in _live_progress_widgets():
        try:
            bar.set_visibility(total > 0)
            bar.value = fraction
            label.text = text
        except Exception:
            logger.debug("Dropping progress widgets for client %s", client_id)
            _progress_widgets.pop(client_id, None)


def set_progress_text(message: str) -> None:
    """Broadcast a status message without touching the bar."""
    state.sync_message = message
    for client_id, (_bar, label) in _live_progress_widgets():
        try:
            label.text = message
        except Exception:  # pragma: no cover - defensive
            _progress_widgets.pop(client_id, None)


def hide_progress() -> None:
    """Hide every registered progress bar."""
    for client_id, (bar, _label) in _live_progress_widgets():
        try:
            bar.set_visibility(False)
        except Exception:  # pragma: no cover - defensive
            _progress_widgets.pop(client_id, None)
