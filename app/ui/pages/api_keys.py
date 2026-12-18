from __future__ import annotations

import logging
from datetime import date
from typing import Any

import httpx
from nicegui import ui

from app.repository import (
    add_local_key,
    link_local_key,
    list_api_keys,
    list_services,
    list_users,
    mark_api_key_revoked,
    update_api_key_expiry,
)
from app.ui import state as _st
from app.ui.callback_helpers import format_http_error
from app.ui.helpers import (
    add_copyable_slots,
    add_export_button,
    add_row_numbers,
    add_service_context_menu,
    build_service_name_map,
    build_user_email_map,
    format_environment,
    format_service_label,
    make_row_key,
    make_sortable,
    model_to_export_dict,
    refresh_if_needed,
    resolve_service_name,
    resolve_user_email,
)
from app.ui.shell import build_shell, ensure_theme_preference
from app.ui.state import (
    PAGE_RESPONSE_TIMEOUT,
    build_api_client,
    ensure_admin_auth,
    get_view_environment,
    handle_unauthorized,
    refresh_status_badge,
)
from app.ui.sync_handlers import handle_entity_sync, handle_full_sync

logger = logging.getLogger(__name__)


def _parse_filter_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.split("T", 1)[0])
    except ValueError:
        return None


def _matches_expiry_range(expiry_value: str | None, start_date: date | None, end_date: date | None) -> bool:
    if not start_date and not end_date:
        return True
    expiry_date = _parse_filter_date(expiry_value)
    if not expiry_date:
        return False
    if start_date and expiry_date < start_date:
        return False
    if end_date and expiry_date > end_date:
        return False
    return True


def _matches_search(
    search_term: str,
    key_id: str | None,
    service_id: str | None,
    service_name: str,
    name: str | None,
    created_by: str | None,
    created_by_email: str | None = None,
) -> bool:
    if not search_term:
        return True
    return (
        search_term in (key_id or "").lower()
        or search_term in (service_id or "").lower()
        or search_term in service_name.lower()
        or search_term in (name or "").lower()
        or search_term in (created_by or "").lower()
        or search_term in (created_by_email or "").lower()
    )


async def _link_created_local_key(
    local_row_id: int,
    service_id: str,
    environment: str,
    key_name: str,
) -> bool:
    """Attach the remote key id to a just-created local key row.

    The create-key endpoint returns only the secret string (data/openapi.yaml:727), so
    the id has to be recovered from ``api_keys`` after the follow-up sync.  Matching is
    by name, taking the newest by ``created_at`` when names collide -- correct here
    because the key was created seconds ago.

    Never raises.  The secret is already stored by the time this runs, and failing to
    label it must not be escalated into losing it.
    """
    try:
        keys = await list_api_keys([service_id], environment=environment)
        matches = [key for key in keys if key.name == key_name]
        if not matches:
            return False
        newest = max(matches, key=lambda key: key.created_at or "")
        return await link_local_key(local_row_id, newest.id)
    except Exception:  # noqa: BLE001 - a failed link is a labelling problem, not a data loss one
        logger.exception("Could not link local key %s to its remote key", local_row_id)
        return False


def _extract_api_key_secret(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        raise ValueError("Unexpected API response when creating API key")
    data = payload.get("data")
    if isinstance(data, str) and data.strip():
        return data
    raise ValueError("API key secret missing in response; expected data string")


@ui.page("/api-keys", response_timeout=PAGE_RESPONSE_TIMEOUT)
async def api_keys_page() -> None:
    async def refresh_service_options() -> None:  # pragma: no cover
        options = {svc.id: format_service_label(svc) for svc in await list_services(get_view_environment())}
        service_select.set_options(options)
        if service_select.value:
            service_select.value = [v for v in service_select.value if v in options]

    async def handle_view_env_change() -> None:  # pragma: no cover
        await refresh_service_options()
        await refresh_if_needed(render_table)

    status_badge, sync_label, refresh_button, dark_mode, theme_button = build_shell(
        on_view_env_change=handle_view_env_change
    )
    await ensure_theme_preference(dark_mode, theme_button)

    async def page_refresh():  # pragma: no cover
        await handle_full_sync(status_badge, sync_label)

    async def page_sync_api_keys(
        environment: str | None = None,
        service_ids: list[str] | None = None,
        include_revoked: bool = False,
    ):  # pragma: no cover
        envs = [environment] if environment else None
        sync_kwargs: dict[str, Any] = {}
        if service_ids:
            sync_kwargs["service_ids"] = service_ids
        if include_revoked:
            sync_kwargs["include_revoked"] = include_revoked
        method_kwargs = {"sync_api_keys": sync_kwargs} if sync_kwargs else None
        await handle_entity_sync(
            ["sync_api_keys"],
            status_badge,
            sync_label,
            "API keys",
            pre_sync=None if service_ids else ["sync_services"],
            environments=envs,
            method_kwargs=method_kwargs,
        )

    refresh_button.on_click(page_refresh)
    await refresh_status_badge(status_badge)

    with ui.column().classes("p-8 gap-6 w-full max-w-none"):
        ui.label("API Keys").classes("text-lg font-semibold")

        with ui.dialog() as create_dialog, ui.card().classes("p-6 w-full max-w-3xl"):
            ui.label("Create Personal API Key").classes("text-md font-semibold")
            create_env = ui.select(
                {env: env.title() for env in _st.config.api_hosts},
                value=_st.state.environment,
                label="Environment",
            ).classes("w-full md:w-1/2")
            create_service = (
                ui.select({}, label="Service", with_input=True).props("clearable").classes("w-full md:w-1/2")
            )
            create_name = ui.input(label="Key Name").props("clearable").classes("w-full md:w-1/2")
            create_type = ui.select(
                {"normal": "Normal", "team": "Team", "test": "Test"},
                value="normal",
                label="Key Type",
            ).classes("w-full md:w-1/2")
            with ui.row().classes("gap-2"):
                submit_button = ui.button("Create API Key", color="green")
                ui.button("Cancel", on_click=create_dialog.close, color="gray")

        async def refresh_create_service_options() -> None:  # pragma: no cover
            options = {svc.id: format_service_label(svc) for svc in await list_services(create_env.value)}
            create_service.set_options(options)
            if create_service.value not in options:
                create_service.value = None

        async def handle_create_env_change(_=None) -> None:  # pragma: no cover
            await refresh_create_service_options()

        async def handle_create_api_key() -> None:  # pragma: no cover
            environment = create_env.value
            service_id = create_service.value
            name = (create_name.value or "").strip()
            key_type = create_type.value
            if not (environment and service_id and name and key_type):
                ui.notify(
                    "Environment, service, name, and type are required",
                    color="red",
                )
                return
            if not await ensure_admin_auth(environment, sync_label):
                return
            api = await build_api_client(environment)
            submit_button.disable()
            try:
                try:
                    payload = await api.create_api_key(service_id, name, key_type)
                except httpx.HTTPStatusError as exc:
                    if exc.response is not None and exc.response.status_code == 401:
                        handle_unauthorized(sync_label, environment)
                        return
                    ui.notify(
                        f"Failed to create API key: {format_http_error(exc)}",
                        color="red",
                    )
                    return
                except httpx.RequestError as exc:
                    ui.notify(
                        f"Could not reach the notification API: {exc}",
                        color="red",
                    )
                    return
                except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                    ui.notify(f"Error creating API key: {exc}", color="red")
                    return
                try:
                    secret = _extract_api_key_secret(payload)
                except ValueError as exc:
                    ui.notify(str(exc), color="red")
                    return
                data = payload.get("data") if isinstance(payload, dict) else None
                stored_name = name
                stored_type = (data.get("key_type") if isinstance(data, dict) else None) or key_type
                try:
                    local_row_id = await add_local_key(
                        _st.encryption,
                        service_id,
                        environment,
                        stored_name,
                        secret,
                        stored_type,
                    )
                except Exception as exc:  # noqa: BLE001 - the remote key exists; never lose it silently
                    ui.notify(
                        f"API key was created remotely but could not be stored locally: {exc}",
                        color="red",
                        timeout=0,
                        close_button=True,
                    )
                    return
            finally:
                submit_button.enable()
            ui.notify("API key created and stored locally", color="green")
            from app.ui.pages.settings_page import render_local_keys

            await refresh_if_needed(render_local_keys)
            create_dialog.close()
            await page_sync_api_keys(environment, service_ids=[service_id])
            # Only now does api_keys hold the row this secret belongs to.
            if not await _link_created_local_key(local_row_id, service_id, environment, stored_name):
                ui.notify(
                    "API key stored, but it could not be matched to a remote key. "
                    "Its expiry will not be shown until the next sync.",
                    color="warning",
                )
            await refresh_if_needed(render_local_keys)
            await refresh_if_needed(render_table)

        async def handle_open_create_dialog() -> None:  # pragma: no cover
            create_env.value = _st.state.environment
            await refresh_create_service_options()
            create_dialog.open()

        create_env.on_value_change(handle_create_env_change)
        submit_button.on_click(handle_create_api_key)

        selected_api_key: dict[str, Any] = {}
        pending_revoke: dict[str, str] = {}

        with ui.dialog() as manage_dialog, ui.card().classes("p-6 w-full max-w-lg"):
            ui.label("Manage API Key").classes("text-md font-semibold")
            selected_key_label = ui.label("")
            expiry_input = ui.input(label="Expiry Date").props("clearable type=date")
            with ui.row().classes("gap-2"):
                update_button = ui.button("Update Expiry", color="primary")
                revoke_button = ui.button("Revoke Key", color="negative")
                ui.button("Close", on_click=manage_dialog.close, color="gray")

        with ui.dialog() as revoke_dialog, ui.card():
            ui.label("Confirm API Key Revocation").classes("text-md font-semibold")
            revoke_message = ui.label("")
            with ui.row().classes("gap-2"):
                confirm_revoke_button = ui.button("Revoke Key", color="negative")
                ui.button("Cancel", on_click=revoke_dialog.close, color="gray")

        def resolve_selected_key() -> dict[str, Any] | None:  # pragma: no cover
            return selected_api_key if selected_api_key.get("id") else None

        def resolve_selected_environment(
            key: dict[str, Any],
        ) -> str | None:  # pragma: no cover
            env_value = key.get("environment_value") or key.get("environment")
            if not env_value or env_value == "unknown":
                return None
            return env_value

        def update_manage_fields(
            key: dict[str, Any] | None,
        ) -> None:  # pragma: no cover
            if not key:
                selected_key_label.text = "No API key selected."
                expiry_input.value = ""
                return
            key_id = key.get("id")
            key_name = key.get("name") or ""
            service_id = key.get("service_id") or ""
            selected_key_label.text = f"Selected: {key_name} ({key_id}) - Service {service_id}"
            expiry_value = key.get("expiry_date") or ""
            expiry_input.value = expiry_value.split("T", 1)[0] if expiry_value else ""

        async def handle_open_manage_dialog() -> None:  # pragma: no cover
            key = resolve_selected_key()
            if not key:
                ui.notify("Select an API key from the table first", color="red")
                return
            update_manage_fields(key)
            manage_dialog.open()

        async def handle_update_expiry() -> None:  # pragma: no cover
            key = resolve_selected_key()
            expiry_date = (expiry_input.value or "").strip()
            if not key or not expiry_date:
                ui.notify("Select an API key and expiry date", color="red")
                return
            environment = resolve_selected_environment(key)
            service_id = key.get("service_id")
            key_id = key.get("id")
            if not (environment and service_id and key_id):
                ui.notify("Selected API key is missing required details", color="red")
                return
            if not await ensure_admin_auth(environment, sync_label):
                return
            api = await build_api_client(environment)
            try:
                await api.update_api_key_expiry(service_id, key_id, expiry_date)
            except httpx.HTTPStatusError as exc:
                if exc.response is not None and exc.response.status_code == 401:
                    handle_unauthorized(sync_label, environment)
                    return
                ui.notify(f"Failed to update expiry: {format_http_error(exc)}", color="red")
                return
            except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                ui.notify(f"Error updating expiry: {exc}", color="red")
                return
            updated = await update_api_key_expiry(
                service_id,
                key_id,
                expiry_date,
                environment=environment,
            )
            if updated:
                ui.notify("API key expiry updated", color="green")
            else:
                ui.notify(
                    "API key updated, but cache is missing. Run sync to refresh.",
                    color="warning",
                )
            selected_api_key["expiry_date"] = expiry_date
            update_manage_fields(resolve_selected_key())
            manage_dialog.close()
            await refresh_if_needed(render_table)

        async def handle_revoke_request() -> None:  # pragma: no cover
            key = resolve_selected_key()
            if not key:
                ui.notify("Select an API key to revoke", color="red")
                return
            environment = resolve_selected_environment(key)
            service_id = key.get("service_id")
            key_id = key.get("id")
            if not (environment and service_id and key_id):
                ui.notify("Selected API key is missing required details", color="red")
                return
            key_name = key.get("name") or ""
            revoke_message.text = f"Revoke API key {key_name} ({key_id})?"
            pending_revoke.clear()
            pending_revoke.update(
                {
                    "environment": environment,
                    "service_id": service_id,
                    "key_id": key_id,
                }
            )
            revoke_dialog.open()

        async def handle_confirm_revoke() -> None:  # pragma: no cover
            revoke_dialog.close()
            if not pending_revoke:
                return
            environment = pending_revoke.get("environment")
            service_id = pending_revoke.get("service_id")
            key_id = pending_revoke.get("key_id")
            pending_revoke.clear()
            if not (environment and service_id and key_id):
                return
            if not await ensure_admin_auth(environment, sync_label):
                return
            api = await build_api_client(environment)
            try:
                await api.revoke_api_key(service_id, key_id)
            except httpx.HTTPStatusError as exc:
                if exc.response is not None and exc.response.status_code == 401:
                    handle_unauthorized(sync_label, environment)
                    return
                ui.notify(f"Failed to revoke API key: {format_http_error(exc)}", color="red")
                return
            except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                ui.notify(f"Error revoking API key: {exc}", color="red")
                return
            updated = await mark_api_key_revoked(
                service_id,
                key_id,
                environment=environment,
            )
            if updated:
                ui.notify("API key revoked", color="green")
            else:
                ui.notify(
                    "API key revoked, but cache is missing. Run sync to refresh.",
                    color="warning",
                )
            selected_api_key["revoked"] = True
            manage_dialog.close()
            await refresh_if_needed(render_table)

        update_button.on_click(handle_update_expiry)
        revoke_button.on_click(handle_revoke_request)
        confirm_revoke_button.on_click(handle_confirm_revoke)

        search_input = (
            ui.input(label="Search by ID, Service ID, Service Name, Name, or Created By")
            .props("clearable")
            .classes("w-full md:w-1/2")
        )
        _services = await list_services(get_view_environment())
        service_options = {svc.id: format_service_label(svc) for svc in _services}
        service_select = (
            ui.select(
                service_options,
                label="Filter by Service",
                with_input=True,
                multiple=True,
            )
            .props("clearable use-chips")
            .classes("w-full md:w-1/2")
        )
        with ui.row().classes("gap-2"):
            expires_from = ui.input(label="Expires from").props("clearable type=date")
            expires_to = ui.input(label="Expires to").props("clearable type=date")
        include_revoked_checkbox = ui.checkbox("Include revoked keys on sync")

        async def handle_sync_keys() -> None:  # pragma: no cover
            await page_sync_api_keys(include_revoked=include_revoked_checkbox.value)
            render_table.refresh()

        @ui.refreshable
        async def render_table() -> None:
            selected_api_key.clear()
            update_manage_fields(None)
            selected_services = service_select.value or []
            start_date = _parse_filter_date(expires_from.value)
            end_date = _parse_filter_date(expires_to.value)
            search_term = (search_input.value or "").strip().lower()
            service_name_map = build_service_name_map(await list_services(get_view_environment()))
            user_email_map = build_user_email_map(await list_users(get_view_environment(), encryption=_st.encryption))
            keys = await list_api_keys(selected_services or None, environment=get_view_environment())
            columns = [
                {"name": "id", "label": "ID", "field": "id"},
                {"name": "environment", "label": "Environment", "field": "environment"},
                {"name": "service_id", "label": "Service", "field": "service_name"},
                {"name": "name", "label": "Name", "field": "name"},
                {"name": "key_type", "label": "Type", "field": "key_type"},
                {"name": "expiry_date", "label": "Expires", "field": "expiry_date"},
                {"name": "revoked", "label": "Revoked", "field": "revoked"},
                {"name": "last_used_at", "label": "Last Used", "field": "last_used_at"},
                {"name": "created_by", "label": "Created By", "field": "created_by"},
                {"name": "created_at", "label": "Created", "field": "created_at"},
                {"name": "version", "label": "Version", "field": "version"},
            ]
            keys = [
                key
                for key in keys
                if _matches_expiry_range(key.expiry_date, start_date, end_date)
                and _matches_search(
                    search_term,
                    key.id,
                    key.service_id,
                    service_name_map.get(key.service_id, ""),
                    key.name,
                    key.created_by,
                    resolve_user_email(key.created_by, user_email_map),
                )
            ]
            table_rows: list[dict[str, Any]] = [
                {
                    "_row_key": make_row_key(key.id, key.environment),
                    "id": key.id,
                    "environment": format_environment(key.environment),
                    "environment_value": key.environment,
                    "service_id": key.service_id,
                    "service_name": resolve_service_name(key.service_id, service_name_map),
                    "_full_service_name": service_name_map.get(key.service_id or "", key.service_id or ""),
                    "name": key.name,
                    "key_type": key.key_type,
                    "expiry_date": key.expiry_date.split(".")[0].replace("T", " ") if key.expiry_date else None,
                    "created_by": resolve_user_email(key.created_by, user_email_map),
                    "created_at": key.created_at[:10] if key.created_at else None,
                    "last_used_at": key.last_used_at.split(".")[0].replace("T", " ") if key.last_used_at else None,
                    "revoked": key.revoked,
                    "version": key.version,
                }
                for key in keys
            ]
            with ui.row().classes("w-full items-center"):
                ui.button("Sync API Keys", on_click=handle_sync_keys)
                ui.button(
                    "Manage Selected Key",
                    on_click=handle_open_manage_dialog,
                    color="primary",
                )
                create_button = ui.button("Create Personal API Key", color="green")
                create_button.on_click(handle_open_create_dialog)
                ui.space()
                add_export_button(
                    table_rows,
                    columns,
                    "api_keys.csv",
                    export_rows=lambda: [
                        model_to_export_dict(
                            key,
                            service_name=service_name_map.get(key.service_id or "", key.service_id or ""),
                            created_by_email=resolve_user_email(key.created_by, user_email_map),
                        )
                        for key in keys
                    ],
                    table_ref=lambda: table,
                    sensitive_notice="Includes decrypted creator email addresses.",
                )

            def handle_row_select(e) -> None:  # pragma: no cover
                if e.selection:
                    clicked_key = e.selection[0].get("_row_key")
                    current_key = selected_api_key.get("_row_key")
                    if clicked_key == current_key:
                        selected_api_key.clear()
                        table.selected = []
                        update_manage_fields(None)
                        return
                    selected_api_key.clear()
                    selected_api_key.update(e.selection[0])
                else:
                    selected_api_key.clear()
                update_manage_fields(resolve_selected_key())

            table = ui.table(
                columns=make_sortable(columns),
                rows=table_rows,
                selection="single",
                on_select=handle_row_select,
                pagination={"rowsPerPage": 10},
            )
            table.props("row-key=_row_key").classes("w-full")
            add_row_numbers(table)
            add_copyable_slots(table, table_rows)
            add_service_context_menu(table, column_name="service_id")

        search_input.on_value_change(lambda _: render_table.refresh())
        service_select.on_value_change(lambda _: render_table.refresh())
        expires_from.on_value_change(lambda _: render_table.refresh())
        expires_to.on_value_change(lambda _: render_table.refresh())
        await render_table()
