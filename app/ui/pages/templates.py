from __future__ import annotations

from typing import Any

import httpx
from nicegui import ui

from app.repository import (
    list_communication_items,
    list_provider_details,
    list_services,
    list_templates,
    update_template_communication_item,
    update_template_provider,
    upsert_services,
    upsert_templates,
)
from app.ui import state as _st
from app.ui.helpers import (
    add_comm_item_context_menu,
    add_copyable_slots,
    add_export_button,
    add_row_numbers,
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
from app.ui.permission_helpers import validate_typed_challenge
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
from app.ui.template_copy_helpers import (
    client_base_url,
    copy_block_reason,
    copy_templates,
    execute_copy,
    format_results,
    is_copy_environment,
)

NO_SELECTION = "__none__"  # select value for "remove the value"; a None select value means "nothing picked"
NO_PROVIDER_LABEL = (
    "None (sends fail)"  # no template or service provider: notification-api raises InvalidProviderException
)


def resolve_selection_change(current: str | None, selected: str | None) -> tuple[bool, str | None]:
    """Map a dialog selection to (changed, new id). Unpicked or unchanged means no request."""
    if selected is None:
        return False, current
    new_value = None if selected == NO_SELECTION else selected
    # Case-insensitive so a cached UUID differing only in case doesn't send a pointless request.
    return (new_value or "").lower() != (current or "").lower(), new_value


def service_provider_id(service: Any, template_type: str | None) -> str | None:
    """The service-level fallback provider notification-api uses for *template_type* when the template has none."""
    if service is None or template_type not in ("email", "sms"):
        return None
    key = f"{template_type}_provider_id"
    return service.get(key) if isinstance(service, dict) else getattr(service, key, None)


def _provider_name(provider_id: str, providers: dict[str, Any]) -> str:
    provider = providers.get(provider_id)
    name = (provider.display_name if provider else None) or provider_id
    # notification-api fails the send when the resolved provider is inactive.
    return f"{name} (inactive)" if provider is not None and not provider.active else name


def provider_label(template_provider_id: str | None, service_provider_id: str | None, providers: dict[str, Any]) -> str:
    """What sends this template, in notification-api's order: template provider, then service provider, else none."""
    if template_provider_id:
        return _provider_name(template_provider_id, providers)
    if service_provider_id:
        return f"Service: {_provider_name(service_provider_id, providers)}"
    return NO_PROVIDER_LABEL


def provider_options(
    providers: list[Any], template_type: str | None, service_provider_id: str | None
) -> dict[str, str]:
    """Dialog options: active providers matching the template type (what notification-api accepts).

    The remove option is offered only when the service has a fallback provider; without one,
    notification-api fails every send for the template.
    """
    options: dict[str, str] = {}
    if service_provider_id:
        options[NO_SELECTION] = (
            f"Remove (use service provider: {_provider_name(service_provider_id, {p.id: p for p in providers})})"
        )
    for p in sorted(
        providers, key=lambda p: (p.priority if p.priority is not None else 1_000_000, p.display_name or "")
    ):
        if p.active and p.notification_type == template_type:
            options[p.id] = f"{p.display_name or p.identifier or p.id} ({p.identifier})"
    return options


def provider_update_confirmed(resp: Any, provider_id: str | None) -> bool:
    """True when the API response shows *provider_id* was stored. Guards against a 200 that ignored the change."""
    data = resp.get("data") if isinstance(resp, dict) else None
    if not isinstance(data, dict) or "provider_id" not in data:
        return False
    return (data["provider_id"] or "").lower() == (provider_id or "").lower()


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
            options = {NO_SELECTION: "None (remove)"}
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
            changed, new_value = resolve_selection_change(tmpl.get("_comm_item_id"), comm_select.value)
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

        provider_target: dict[str, Any] = {}

        with ui.dialog() as provider_dialog, ui.card().classes("p-6 w-full max-w-lg"):
            ui.label("Manage Provider").classes("text-md font-semibold")
            provider_template_label = ui.label("")
            provider_env_banner = ui.label("").classes("w-full p-2 rounded text-sm")
            provider_current_label = ui.label("")
            provider_select = ui.select({}, label="Provider", with_input=True).classes("w-full")
            ui.label(
                "Only active providers for this template's type are listed. A template with no provider uses its "
                "service's provider. Run sync to refresh."
            ).classes("text-xs")
            provider_prod_confirm = ui.checkbox("I confirm changing this template in PRODUCTION")
            with ui.row().classes("gap-2"):
                provider_save_button = ui.button("Save", color="primary")
                ui.button("Cancel", on_click=provider_dialog.close, color="gray")

        async def handle_open_provider_dialog() -> None:  # pragma: no cover
            tmpl = dict(selected_template)
            env = tmpl.get("environment_value")
            if not tmpl.get("id") or not env:
                ui.notify("Select a template from the table first", color="red")
                return
            providers = await list_provider_details(env)
            svc_provider = tmpl.get("_service_provider_id")
            provider_select.set_options(provider_options(providers, tmpl.get("template_type"), svc_provider))
            provider_select.value = None
            current = tmpl.get("_provider_id")
            provider_template_label.text = f"Template: {tmpl.get('_full_name')} ({tmpl['id']})"
            provider_current_label.text = (
                f"Current: {provider_label(current, svc_provider, {p.id: p for p in providers})}"
            )
            protected = await is_env_protected(env)
            provider_prod_confirm.value = False
            provider_prod_confirm.set_visibility(protected)
            if protected:
                provider_env_banner.text = f"PRODUCTION ENVIRONMENT -- {env}"
                provider_env_banner.classes(replace="w-full p-2 rounded text-sm bg-red-600 text-white font-bold")
            else:
                provider_env_banner.text = f"Environment: {env}"
                provider_env_banner.classes(replace="w-full p-2 rounded text-sm bg-gray-200 text-gray-800")
            # Pin the target at open so a table refresh or new selection can't redirect the save.
            provider_target.clear()
            provider_target.update(tmpl)
            provider_dialog.open()

        async def handle_save_provider() -> None:  # pragma: no cover
            tmpl = dict(provider_target)
            env = tmpl["environment_value"]
            changed, new_value = resolve_selection_change(tmpl.get("_provider_id"), provider_select.value)
            if not changed:
                ui.notify("Pick a different provider, or Cancel", color="warning")
                return
            # Re-resolved at submit so a stale banner can't skip the confirmation.
            if await is_env_protected(env) and not provider_prod_confirm.value:
                ui.notify("Confirm the production checkbox to change this template", color="red")
                return
            if not await ensure_admin_auth(env, sync_label):
                return
            api = await build_api_client(env)
            try:
                # Refresh the service first: the removal guard below must not rely on a stale sync snapshot.
                live_service = await api.get_service(tmpl["service_id"])
                if not isinstance(live_service, dict) or live_service.get("id") != tmpl["service_id"]:
                    ui.notify("Could not read the template's service from the API. Nothing was changed.", color="red")
                    return
                await upsert_services([live_service], env)
                if new_value is None and not service_provider_id(live_service, tmpl.get("template_type")):
                    ui.notify(
                        "The service has no provider, so removing this one would fail every send. Nothing was changed.",
                        color="red",
                    )
                    await refresh_if_needed(render_table)
                    return
                resp = await api.update_template_provider(tmpl["service_id"], tmpl["id"], new_value)
            except httpx.HTTPStatusError as exc:
                if exc.response is not None and exc.response.status_code == 401:
                    handle_unauthorized(sync_label, env)
                    return
                ui.notify(f"Failed to update template: {format_http_error(exc)}", color="red")
                return
            except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                ui.notify(f"Error updating template: {exc}", color="red")
                return
            if not provider_update_confirmed(resp, new_value):
                ui.notify(
                    "The API accepted the request but did not confirm the new provider. Sync templates to check.",
                    color="warning",
                    timeout=0,
                    close_button=True,
                )
                provider_dialog.close()
                return
            version = ((resp or {}).get("data") or {}).get("version")
            if await update_template_provider(tmpl["id"], env, new_value, version=version):
                ui.notify("Template provider updated", color="green")
            else:
                ui.notify("Template updated, but cache is missing. Run sync to refresh.", color="warning")
            provider_dialog.close()
            await refresh_if_needed(render_table)

        provider_save_button.on_click(handle_save_provider)

        # ------------------------------------------------------------------
        # Copy templates to another service in the same dev/staging environment.
        # Logic and the production guard live in app/ui/template_copy_helpers.py.
        # Flow: pick -> Preview (live reads, no writes) -> type the target service name -> Copy.
        # ------------------------------------------------------------------
        copy_preview: dict[str, Any] = {}
        copy_service_names: dict[str, str] = {}
        # Set synchronously: button.disable() is a client round-trip, so two fast clicks could both run.
        copy_in_flight: dict[str, bool] = {}

        with ui.dialog() as copy_dialog, ui.card().classes("p-6 w-full max-w-2xl"):
            ui.label("Copy Templates to Another Service").classes("text-md font-semibold")
            ui.label(
                "Creates NEW templates in the target service, in the same environment. Dev and staging only. "
                "The source templates are not changed."
            ).classes("text-sm")
            copy_env_select = ui.select([], label="Environment").classes("w-full")
            copy_source_select = ui.select({}, label="Source service", with_input=True).classes("w-full")
            copy_ids_select = (
                ui.select({}, label="Templates to copy", with_input=True, multiple=True)
                .props("use-chips")
                .classes("w-full")
            )
            copy_target_select = ui.select({}, label="Target service", with_input=True).classes("w-full")
            copy_preview_button = ui.button("Preview (makes no changes)", color="primary")
            copy_results_label = ui.label("").classes("whitespace-pre-wrap text-sm font-mono")
            with ui.column().classes("gap-2 w-full") as copy_confirm_section:
                copy_confirm_hint = ui.label("").classes("whitespace-pre-wrap text-sm text-red-600 font-semibold")
                copy_confirm_input = ui.input(label="Type the exact target service name").classes("w-full")
                copy_execute_button = ui.button("Copy", color="negative")
            ui.button("Close", on_click=copy_dialog.close, color="gray")
        copy_confirm_section.set_visibility(False)

        def copy_selection_key() -> tuple:  # pragma: no cover
            return (
                copy_env_select.value,
                copy_source_select.value,
                tuple(copy_ids_select.value or ()),
                copy_target_select.value,
            )

        def reset_copy_preview() -> None:  # pragma: no cover
            copy_preview.clear()
            copy_results_label.text = ""
            copy_confirm_input.value = ""
            copy_confirm_section.set_visibility(False)

        async def handle_copy_env_change(_e=None) -> None:  # pragma: no cover
            env = copy_env_select.value
            services = await list_services(env) if env else []
            copy_service_names.clear()
            copy_service_names.update({svc.id: svc.name for svc in services})
            options = {svc.id: format_service_label(svc) for svc in services}
            for select in (copy_source_select, copy_target_select):
                select.value = None
                select.set_options(options)
            copy_ids_select.value = []
            copy_ids_select.set_options({})
            reset_copy_preview()

        async def handle_copy_source_change(_e=None) -> None:  # pragma: no cover
            env, source = copy_env_select.value, copy_source_select.value
            rows = await list_templates(source, environment=env) if env and source else []
            copy_ids_select.value = []
            copy_ids_select.set_options(
                {t.id: f"{t.name} ({t.template_type})" for t in rows if not t.archived and not t.hidden}
            )
            reset_copy_preview()

        async def handle_open_copy_dialog() -> None:  # pragma: no cover
            envs = [env for env in _st.config.api_hosts if is_copy_environment(env)]
            if not envs:
                ui.notify("Template copy is only available in dev and staging.", color="warning")
                return
            copy_env_select.value = None
            copy_env_select.set_options(envs)
            await handle_copy_env_change()
            copy_dialog.open()

        async def guarded_copy_client(env: str):  # pragma: no cover
            """The API client for *env*, or None (after notifying) when copying there is refused."""
            if not await ensure_admin_auth(env, sync_label):
                return None
            api = await build_api_client(env)
            reason = copy_block_reason(env, api, _st.config.non_production_environments)
            if reason:
                ui.notify(reason, color="red", timeout=0, close_button=True)
                return None
            return api

        def notify_copy_error(exc: Exception, env: str, prefix: str) -> None:  # pragma: no cover
            if isinstance(exc, httpx.HTTPStatusError):
                if exc.response is not None and exc.response.status_code == 401:
                    handle_unauthorized(sync_label, env)
                    return
                ui.notify(f"{prefix}: {format_http_error(exc)}", color="red", timeout=0, close_button=True)
                return
            ui.notify(f"{prefix}: {exc}", color="red", timeout=0, close_button=True)

        async def handle_copy_preview() -> None:  # pragma: no cover
            reset_copy_preview()
            key = copy_selection_key()
            env, source, ids, target = key
            if not (env and source and ids and target):
                ui.notify("Pick an environment, a source service, templates and a target service", color="warning")
                return
            api = await guarded_copy_client(env)
            if api is None:
                return
            try:
                results = await copy_templates(
                    api, source_service_id=source, target_service_id=target, template_ids=ids, apply=False
                )
            except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                notify_copy_error(exc, env, "Preview failed")
                return
            copy_results_label.text = format_results(results)
            planned = sum(r.status == "planned" for r in results)
            if not planned:
                ui.notify("Nothing to copy: every template was skipped or failed.", color="warning")
                return
            target_name = copy_service_names.get(target, "")
            copy_preview.update(key=key, planned=planned, target_name=target_name)
            copy_confirm_hint.text = (
                f"This CREATES {planned} new template(s) in {target_name or '(unnamed service)'} ({target}), "
                f"environment {env} -> {client_base_url(api)}.\n"
                "This tool cannot delete them afterwards.\n"
                f"Type the target service name exactly to continue: {target_name}"
            )
            copy_execute_button.text = f"Create {planned} template(s) in {target_name}"
            copy_confirm_section.set_visibility(True)

        async def handle_copy_execute() -> None:  # pragma: no cover
            if copy_in_flight.get("busy"):
                ui.notify("A template copy is already running.", color="red")
                return
            preview = dict(copy_preview)
            if not preview or preview["key"] != copy_selection_key():
                ui.notify("The selection changed since the preview. Run Preview again.", color="red")
                return
            if not validate_typed_challenge(copy_confirm_input.value, preview["target_name"]):
                ui.notify("Type the target service name exactly to confirm.", color="red")
                return
            env, source, ids, target = preview["key"]
            copy_in_flight["busy"] = True
            copy_execute_button.disable()
            try:
                api = await guarded_copy_client(env)  # re-checked at submit, against the client that sends
                if api is None:
                    return
                try:
                    results, audit_path = await execute_copy(
                        api, environment=env, source_service_id=source, target_service_id=target, template_ids=list(ids)
                    )
                except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
                    notify_copy_error(exc, env, "Copy stopped. Check the target service and the audit record")
                    return
                created = [r.created for r in results if r.created]
                if created:
                    await upsert_templates(created, env, target)
                copy_preview.clear()
                copy_confirm_section.set_visibility(False)
                copy_results_label.text = f"{format_results(results)}\nAudit record: {audit_path}"
                if any(r.status == "failed" for r in results):
                    ui.notify(
                        f"Created {len(created)} template(s); some FAILED. See the results.",
                        color="red",
                        timeout=0,
                        close_button=True,
                    )
                else:
                    ui.notify(f"Created {len(created)} template(s)", color="green")
                await refresh_if_needed(render_table)
            finally:
                copy_in_flight["busy"] = False
                copy_execute_button.enable()

        copy_env_select.on_value_change(handle_copy_env_change)
        copy_source_select.on_value_change(handle_copy_source_change)
        copy_ids_select.on_value_change(lambda _: reset_copy_preview())
        copy_target_select.on_value_change(lambda _: reset_copy_preview())
        copy_preview_button.on_click(handle_copy_preview)
        copy_execute_button.on_click(handle_copy_execute)

        @ui.refreshable
        async def render_table() -> None:  # pragma: no cover
            services = await list_services(get_view_environment())
            service_name_map = build_service_name_map(services)
            service_map = {(svc.id, svc.environment): svc for svc in services}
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
            provider_map = {p.id: p for p in await list_provider_details(get_view_environment())}
            columns = [
                {"name": "id", "label": "ID", "field": "id"},
                {"name": "environment", "label": "Environment", "field": "environment"},
                {"name": "service_id", "label": "Service", "field": "service_name"},
                {"name": "name", "label": "Name", "field": "name"},
                {"name": "template_type", "label": "Type", "field": "template_type"},
                {"name": "version", "label": "Version", "field": "version"},
                {"name": "com_item", "label": "Com Item", "field": "com_item"},
                {"name": "provider", "label": "Provider", "field": "provider"},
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

            def _svc_provider(row) -> str | None:
                return service_provider_id(service_map.get((row.service_id, row.environment)), row.template_type)

            def _template_export_row(row) -> dict[str, Any]:
                _, _, ci_name, ci_num = _resolve_comm_item(row)
                return model_to_export_dict(
                    row,
                    service_name=service_name_map.get(row.service_id, row.service_id),
                    communication_item_name=ci_name,
                    communication_item_va_profile_item_id=ci_num,
                    provider_name=provider_label(row.provider_id, _svc_provider(row), provider_map),
                )

            table_rows: list[dict[str, Any]] = []
            for row in rows:
                com_display, ci_id, ci_name, ci_num = _resolve_comm_item(row)
                svc_provider = _svc_provider(row)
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
                        "provider": provider_label(row.provider_id, svc_provider, provider_map),
                        "_provider_id": row.provider_id,
                        "_service_provider_id": svc_provider,
                        "_provider_title": row.provider_id or svc_provider or "No template or service provider",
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
                ui.button("Manage Provider", on_click=handle_open_provider_dialog, color="primary")
                ui.button("Copy Templates", on_click=handle_open_copy_dialog, color="primary")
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
            add_row_numbers(table)
            add_copyable_slots(table, table_rows)
            add_service_context_menu(table, column_name="service_id")
            add_comm_item_context_menu(table, column_name="com_item")
            table.add_slot(
                "body-cell-provider",
                '<q-td :props="props"><span :title="props.row._provider_title">{{ props.value }}</span></q-td>',
            )

        async def handle_template_search_event(e) -> None:  # pragma: no cover
            nonlocal template_search_query
            template_search_query = (getattr(e, "value", None) or "").strip().lower()
            await refresh_if_needed(render_table)

        service_select.on_value_change(lambda _: render_table.refresh())
        type_select.on_value_change(lambda _: render_table.refresh())
        template_search.on_value_change(handle_template_search_event)
        await render_table()
