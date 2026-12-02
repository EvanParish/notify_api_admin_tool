from __future__ import annotations

from typing import Any

import httpx
from nicegui import ui

from app.repository import (
    list_communication_items,
    list_services,
    list_templates,
    update_template_communication_item,
)
from app.ui.helpers import (
    add_comm_item_context_menu,
    add_copyable_slots,
    add_export_button,
    add_service_context_menu,
    build_service_name_map,
    format_environment,
    format_service_label,
    make_row_key,
    make_sortable,
    model_to_export_dict,
    refresh_if_needed,
    resolve_service_name,
    truncate_text,
)
from app.ui.http_errors import format_http_error
from app.ui.shell import build_shell, ensure_theme_preference
from app.ui.state import (
    PAGE_RESPONSE_TIMEOUT,
    build_api_client,
    ensure_admin_auth,
    get_view_environment,
    handle_unauthorized,
    is_env_protected,
    refresh_status_badge,
)
from app.ui.sync_handlers import handle_entity_sync, handle_full_sync

NO_COMM_ITEM = "__none__"  # select value for "no communication item"; a None select value means "nothing picked"


def resolve_comm_item_change(current: str | None, selected: str | None) -> tuple[bool, str | None]:
    """Map the dialog selection to (changed, new communication_item_id). Unpicked or unchanged means no request."""
    if selected is None:
        return False, current
    new_value = None if selected == NO_COMM_ITEM else selected
    # Case-insensitive so a cached UUID differing only in case doesn't send a pointless request.
    return (new_value or "").lower() != (current or "").lower(), new_value


@ui.page("/templates", response_timeout=PAGE_RESPONSE_TIMEOUT)
async def templates_page() -> None:
    template_search_query = ""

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

    async def page_sync_templates():  # pragma: no cover
        await handle_entity_sync(
            ["sync_templates"],
            status_badge,
            sync_label,
            "templates",
            pre_sync=["sync_services"],
        )

    refresh_button.on_click(page_refresh)
    await refresh_status_badge(status_badge)

    with ui.column().classes("p-8 gap-6 w-full max-w-none"):
        ui.label("Templates").classes("text-lg font-semibold")
        template_search = (
            ui.input(label="Search by Template ID, Name, Service ID, or Service Name")
            .props("clearable")
            .classes("w-full md:w-1/2")
        )
        filter_row = ui.row().classes("gap-2")  # noqa: F841
        _services = await list_services(get_view_environment())
        service_options = {svc.id: format_service_label(svc) for svc in _services}
        type_options = {"email": "Email", "sms": "SMS"}
        service_select = (
            ui.select(service_options, label="Service", with_input=True, multiple=True)
            .props("clearable use-chips")
            .classes("w-full md:w-1/2")
        )
        type_select = (
            ui.select(type_options, label="Type", with_input=True).props("clearable").classes("w-full md:w-1/2")
        )

        async def handle_sync_templates() -> None:  # pragma: no cover
            await page_sync_templates()
            render_table.refresh()

        selected_template: dict[str, Any] = {}
        comm_target: dict[str, Any] = {}

        with ui.dialog() as comm_dialog, ui.card().classes("p-6 w-full max-w-lg"):
            ui.label("Manage Communication Item").classes("text-md font-semibold")
            comm_template_label = ui.label("")
            comm_env_banner = ui.label("").classes("w-full p-2 rounded text-sm")
            comm_current_label = ui.label("")
            comm_select = ui.select({}, label="Communication Item", with_input=True).classes("w-full")
            comm_prod_confirm = ui.checkbox("I confirm changing this template in PRODUCTION")
            with ui.row().classes("gap-2"):
                comm_save_button = ui.button("Save", color="primary")
                ui.button("Cancel", on_click=comm_dialog.close, color="gray")

        async def handle_open_comm_dialog() -> None:  # pragma: no cover
            tmpl = dict(selected_template)
            env = tmpl.get("environment_value")
            if not tmpl.get("id") or not env:
                ui.notify("Select a template from the table first", color="red")
                return
            items = sorted(await list_communication_items(env), key=lambda ci: ci.va_profile_item_id or 0)
            options = {NO_COMM_ITEM: "None (remove)"}
            options.update({ci.id: f"{ci.va_profile_item_id} - {ci.name}" for ci in items})
            current = tmpl.get("_comm_item_id")
            comm_select.set_options(options)
            comm_select.value = None
            comm_template_label.text = f"Template: {tmpl.get('_full_name')} ({tmpl['id']})"
            if current:
                comm_current_label.text = f"Current: {options.get(current, f'{current} (not in local cache)')}"
            else:
                comm_current_label.text = "Current: None"
            protected = await is_env_protected(env)
            comm_prod_confirm.value = False
            comm_prod_confirm.set_visibility(protected)
            if protected:
                comm_env_banner.text = f"PRODUCTION ENVIRONMENT -- {env}"
                comm_env_banner.classes(replace="w-full p-2 rounded text-sm bg-red-600 text-white font-bold")
            else:
                comm_env_banner.text = f"Environment: {env}"
                comm_env_banner.classes(replace="w-full p-2 rounded text-sm bg-gray-200 text-gray-800")
            # Pin the target at open so a table refresh or new selection can't redirect the save.
            comm_target.clear()
            comm_target.update(tmpl)
            comm_dialog.open()

        async def handle_save_comm_item() -> None:  # pragma: no cover
            tmpl = dict(comm_target)
            env = tmpl["environment_value"]
            changed, new_value = resolve_comm_item_change(tmpl.get("_comm_item_id"), comm_select.value)
            if not changed:
                ui.notify("Pick a different communication item, or Cancel", color="warning")
                return
            # Re-resolved at submit so a stale banner can't skip the confirmation.
            if await is_env_protected(env) and not comm_prod_confirm.value:
                ui.notify("Confirm the production checkbox to change this template", color="red")
                return
            if not await ensure_admin_auth(env, sync_label):
                return
            api = await build_api_client(env)
            try:
                resp = await api.update_template_communication_item(tmpl["service_id"], tmpl["id"], new_value)
            except httpx.HTTPStatusError as exc:
                if exc.response is not None and exc.response.status_code == 401:
                    handle_unauthorized(sync_label, env)
                    return
                ui.notify(f"Failed to update template: {format_http_error(exc)}", color="red")
                return
            except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                ui.notify(f"Error updating template: {exc}", color="red")
                return
            version = ((resp or {}).get("data") or {}).get("version")
            if await update_template_communication_item(tmpl["id"], env, new_value, version=version):
                ui.notify("Template communication item updated", color="green")
            else:
                ui.notify("Template updated, but cache is missing. Run sync to refresh.", color="warning")
            comm_dialog.close()
            await refresh_if_needed(render_table)

        comm_save_button.on_click(handle_save_comm_item)

        @ui.refreshable
        async def render_table() -> None:  # pragma: no cover
            service_name_map = build_service_name_map(await list_services(get_view_environment()))
            selected_services = service_select.value or []
            selected_type = type_select.value
            rows = await list_templates(
                selected_services or None,
                selected_type,
                environment=get_view_environment(),
            )
            if template_search_query:
                rows = [
                    row
                    for row in rows
                    if template_search_query in (row.id or "").lower()
                    or template_search_query in (row.name or "").lower()
                    or template_search_query in (row.service_id or "").lower()
                    or template_search_query in (service_name_map.get(row.service_id, "")).lower()
                ]
            comm_items = await list_communication_items(get_view_environment())
            comm_item_map = {(ci.id, ci.environment): ci for ci in comm_items}
            columns = [
                {"name": "id", "label": "ID", "field": "id"},
                {"name": "environment", "label": "Environment", "field": "environment"},
                {"name": "service_id", "label": "Service", "field": "service_name"},
                {"name": "name", "label": "Name", "field": "name"},
                {"name": "template_type", "label": "Type", "field": "template_type"},
                {"name": "version", "label": "Version", "field": "version"},
                {"name": "com_item", "label": "Com Item", "field": "com_item"},
                {"name": "archived", "label": "Archived", "field": "archived"},
                {"name": "hidden", "label": "Hidden", "field": "hidden"},
                {"name": "updated_at", "label": "Updated", "field": "updated_at"},
                {"name": "subject", "label": "Subject", "field": "subject"},
                {"name": "content", "label": "Content", "field": "content"},
            ]

            def _resolve_comm_item(row):
                ci = comm_item_map.get((row.communication_item_id, row.environment))
                if ci:
                    return ci.va_profile_item_id, ci.id, ci.name, ci.va_profile_item_id
                return None, row.communication_item_id, None, None

            def _template_export_row(row) -> dict[str, Any]:
                _, _, ci_name, ci_num = _resolve_comm_item(row)
                return model_to_export_dict(
                    row,
                    service_name=service_name_map.get(row.service_id, row.service_id),
                    communication_item_name=ci_name,
                    communication_item_va_profile_item_id=ci_num,
                )

            table_rows: list[dict[str, Any]] = []
            for row in rows:
                com_display, ci_id, ci_name, ci_num = _resolve_comm_item(row)
                table_rows.append(
                    {
                        "_row_key": make_row_key(row.id, row.environment),
                        "id": row.id,
                        "environment": format_environment(row.environment),
                        "environment_value": row.environment,
                        "service_id": row.service_id,
                        "service_name": resolve_service_name(row.service_id, service_name_map),
                        "_full_service_name": service_name_map.get(row.service_id, row.service_id),
                        "name": truncate_text(row.name),
                        "_full_name": row.name,
                        "template_type": row.template_type,
                        "com_item": com_display,
                        "_comm_item_id": ci_id,
                        "_comm_item_name": ci_name,
                        "_comm_item_va_profile_item_id": ci_num,
                        "version": row.version,
                        "archived": row.archived,
                        "hidden": row.hidden,
                        "updated_at": row.updated_at[:10] if row.updated_at else None,  # Show date only
                        "subject": truncate_text(row.subject),
                        "content": truncate_text(row.content),
                    }
                )
            with ui.row().classes("w-full items-center"):
                ui.button("Sync Templates", on_click=handle_sync_templates)
                ui.button("Manage Communication Item", on_click=handle_open_comm_dialog, color="primary")
                ui.space()
                add_export_button(
                    table_rows,
                    columns,
                    "templates.csv",
                    export_rows=lambda: [_template_export_row(row) for row in rows],
                    table_ref=lambda: table,
                    sensitive_notice="Includes reply-to email addresses.",
                )
            selected_template.clear()

            def handle_row_select(e) -> None:  # pragma: no cover
                clicked = e.selection[0] if e.selection else None
                if clicked and clicked.get("_row_key") == selected_template.get("_row_key"):
                    clicked = None
                    table.selected = []
                selected_template.clear()
                if clicked:
                    selected_template.update(clicked)

            table = ui.table(
                columns=make_sortable(columns),
                rows=table_rows,
                selection="single",
                on_select=handle_row_select,
                pagination={"rowsPerPage": 10},
            )
            table.props("row-key=_row_key").classes("w-full")
            add_copyable_slots(table, table_rows)
            add_service_context_menu(table, column_name="service_id")
            add_comm_item_context_menu(table, column_name="com_item")

        async def handle_template_search_event(e) -> None:  # pragma: no cover
            nonlocal template_search_query
            template_search_query = (getattr(e, "value", None) or "").strip().lower()
            await refresh_if_needed(render_table)

        service_select.on_value_change(lambda _: render_table.refresh())
        type_select.on_value_change(lambda _: render_table.refresh())
        template_search.on_value_change(handle_template_search_event)
        await render_table()
