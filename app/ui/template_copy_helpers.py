"""Pure helpers for copying templates from one service to another within ONE dev or staging environment.

Port of the vanotify-team ``copy_templates.py`` script. Imports no NiceGUI, so everything here is directly
unit-testable. The copy only creates templates in the target service; it never edits or archives the source.

Copying in perf or production would bypass portal template promotion, so :func:`copy_block_reason` gates
every request on three independent checks that must all pass.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.api_client import MockNotificationAPI, NotificationAPI
from app.ui.artifacts import rewrite_json_artifact, write_json_artifact
from app.ui.http_errors import format_http_error, redact_error_message
from app.ui.permission_helpers import is_protected_environment, is_safe_service_id, validate_service_read

_DEV_HOSTS = frozenset({"dev-api.va.gov", "dev.api.notifications.va.gov"})
_STAGING_HOSTS = frozenset({"staging-api.va.gov", "staging.api.notifications.va.gov"})
# Hard-coded on purpose, NOT read from config: NON_PRODUCTION_ENVIRONMENTS includes perf and is
# overridable from the environment. localhost is excluded because a tunnelled production API answers there.
COPY_ALLOWED_HOSTS: dict[str, frozenset[str]] = {
    "dev": _DEV_HOSTS,
    "development": _DEV_HOSTS,
    "staging": _STAGING_HOSTS,
    "stage": _STAGING_HOSTS,
}

# Fields copied from the source template. Everything else in the GET response (id, version, created_at,
# hidden, archived, folder, reply_to, redact_personalisation, ...) is deliberately dropped: create passes
# unknown keys straight into Template(**fields), so e.g. ``id`` would collide with the source template.
COPY_FIELDS = (
    "name",
    "template_type",
    "content",
    "subject",
    "process_type",
    "communication_item_id",
    "provider_id",
    "reply_to_email",
)
SUPPORTED_TYPES = frozenset({"email", "sms"})  # the portal only supports these

TEMPLATE_COPIES_DIR = "data/template_copies"


def is_copy_environment(environment: str | None) -> bool:
    """Whether *environment* is named as dev or staging. Only the first of the three guard checks."""
    return (environment or "").strip().lower() in COPY_ALLOWED_HOSTS


def copy_block_reason(
    environment: str | None, api: NotificationAPI, non_production_environments: Collection[str]
) -> str | None:
    """Return why copying is refused against *api*, or None when it is allowed.

    All three must pass, and each fails closed:
    1. the name is dev/development/staging/stage (hard-coded);
    2. the name is on the declared non-production allowlist;
    3. the client actually sending the requests targets an https dev/staging host. This is the only check
       that catches ``dev`` pointed at a production URL from the Settings page. It reads the client itself,
       so nothing can change between the check and the requests, and it parses with httpx, the parser that
       issues them, so there is no URL parser differential to exploit.
    """
    name = (environment or "").strip().lower()
    allowed_hosts = COPY_ALLOWED_HOSTS.get(name)
    if allowed_hosts is None:
        return f"Template copy is only allowed in dev and staging, not {environment!r}."
    if is_protected_environment(name, non_production_environments):
        return f"{environment!r} is not on NON_PRODUCTION_ENVIRONMENTS, so it is treated as production."
    if isinstance(api, MockNotificationAPI):
        return None  # no network
    base_url = getattr(api, "base_url", "") or ""
    try:
        url = httpx.URL(base_url)
    except httpx.InvalidURL:
        url = None
    if url is None or url.scheme != "https" or url.host.lower() not in allowed_hosts:
        return (
            f"{environment} points at {base_url!r}. Template copy only runs against https://"
            f"{' or https://'.join(sorted(allowed_hosts))}."
        )
    return None


def client_base_url(api: NotificationAPI) -> str:
    return getattr(api, "base_url", None) or "(mock API)"


@dataclass
class CopyResult:
    source_template_id: str
    name: str = ""
    template_type: str = ""
    status: str = ""  # planned | created | skipped | failed
    reason: str = ""
    new_template_id: str = ""
    redacted: bool = False
    warnings: list[str] = field(default_factory=list)
    created: dict[str, Any] | None = None  # API response, for the cache upsert; not audited


def build_create_body(source: dict[str, Any], target_service_id: str) -> dict[str, Any]:
    body = {k: source[k] for k in COPY_FIELDS if source.get(k) is not None}
    body["service"] = target_service_id
    return body


async def copy_templates(
    api: NotificationAPI,
    *,
    source_service_id: str,
    target_service_id: str,
    template_ids: Iterable[str],
    apply: bool,
    on_result: Callable[[CopyResult], None] = lambda _r: None,
) -> list[CopyResult]:
    """Plan (``apply=False``) or perform the copy, calling *on_result* as each template finishes.

    An HTTP error on one template is recorded and the batch continues. Any other error (timeout,
    connection) stops the batch, because the request may have landed and the operator must check.
    """
    ids = list(dict.fromkeys(template_ids))
    if not ids:
        raise ValueError("No templates selected.")
    if source_service_id == target_service_id:
        raise ValueError("Source and target service must differ.")
    # These ids come from the sync cache (API-controlled data) and are interpolated into URL paths.
    unsafe = [i for i in (source_service_id, target_service_id, *ids) if not is_safe_service_id(i)]
    if unsafe:
        raise ValueError(f"Refusing unsafe ids: {', '.join(map(repr, unsafe))}")

    permissions = set(validate_service_read(await api.get_service(target_service_id), target_service_id))
    # The portal enforces case-insensitive name uniqueness per service.
    taken = {(t.get("name") or "").strip().lower() for t in await api.get_templates(target_service_id)}

    results: list[CopyResult] = []
    for template_id in ids:
        result = CopyResult(source_template_id=template_id)
        results.append(result)
        try:
            await _copy_one(api, source_service_id, target_service_id, permissions, taken, result, apply)
        except Exception as exc:  # noqa: BLE001 - recorded, then the batch stops
            result.status = "failed"
            result.reason = (
                f"batch stopped on {type(exc).__name__}: {redact_error_message(str(exc))}. "
                "The request may have landed; check the target service and sync before retrying."
            )
            on_result(result)
            break
        on_result(result)
    return results


async def _copy_one(
    api: NotificationAPI,
    source_service_id: str,
    target_service_id: str,
    permissions: set[str],
    taken: set[str],
    result: CopyResult,
    apply: bool,
) -> None:
    """Fill in *result* for one template. Adds the name to *taken* once a copy is planned or created."""
    try:
        source = await api.get_template(source_service_id, result.source_template_id)
    except httpx.HTTPStatusError as exc:
        result.status, result.reason = "failed", f"read failed: {format_http_error(exc)}"
        return

    result.name = source.get("name") or ""
    result.template_type = source.get("template_type") or ""
    name_key = result.name.strip().lower()

    if source.get("archived"):
        skip = "source template is archived"
    elif source.get("hidden"):
        skip = "source template is hidden"
    elif result.template_type not in SUPPORTED_TYPES:
        skip = f"unsupported template_type {result.template_type!r}"
    elif result.template_type not in permissions:
        skip = f"target service lacks {result.template_type!r} permission"
    elif name_key in taken:
        skip = "name already exists in the target service or earlier in this batch (case-insensitive)"
    else:
        skip = ""
    if skip:
        result.status, result.reason = "skipped", skip
        return

    if source.get("folder"):
        result.warnings.append("source is in a folder; the copy will be at the root")
    if source.get("redact_personalisation"):
        result.warnings.append("source has redact_personalisation=true; the copy will be redacted")
    taken.add(name_key)

    if not apply:
        result.status = "planned"
        return

    try:
        created = await api.create_template(target_service_id, build_create_body(source, target_service_id))
    except httpx.HTTPStatusError as exc:
        result.status, result.reason = "failed", f"create failed: {format_http_error(exc)}"
        return
    result.created = created
    result.new_template_id = str(created.get("id") or "")
    result.status = "created"

    if source.get("redact_personalisation"):
        try:
            await api.redact_template(target_service_id, result.new_template_id)
            result.redacted = True
        except Exception as exc:  # noqa: BLE001 - created but not redacted is a PII concern; say so loudly
            result.status = "failed"
            result.reason = f"CREATED BUT NOT REDACTED ({type(exc).__name__}); redact it manually"


def format_results(results: list[CopyResult]) -> str:
    lines = []
    for r in results:
        line = f"[{r.status.upper()}] {r.template_type or '?'} {(r.name or r.source_template_id)!r}"
        if r.new_template_id:
            line += f" -> {r.new_template_id}"
        if r.reason:
            line += f" ({r.reason})"
        lines.append(line)
        lines.extend(f"    ! {w}" for w in r.warnings)
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    lines.append(", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    return "\n".join(lines)


def _audit_row(result: CopyResult) -> dict[str, Any]:
    row = asdict(result)
    del row["created"]
    return row


async def execute_copy(
    api: NotificationAPI,
    *,
    environment: str,
    source_service_id: str,
    target_service_id: str,
    template_ids: list[str],
    directory: str = TEMPLATE_COPIES_DIR,
) -> tuple[list[CopyResult], str]:
    """Run the copy for real, keeping an audit record (old id -> new id) that survives a crash mid-batch.

    The record is written BEFORE the first request and atomically rewritten after every template.
    Returns the results and the audit file path.
    """
    record: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "environment": environment,
        "base_url": client_base_url(api),
        "source_service_id": source_service_id,
        "target_service_id": target_service_id,
        "template_ids": list(template_ids),
        "outcome": "attempted",
        "results": [],
        "error": None,
    }
    path = write_json_artifact("template_copy", record, directory)

    def on_result(result: CopyResult) -> None:
        record["results"].append(_audit_row(result))
        rewrite_json_artifact(path, record)

    try:
        results = await copy_templates(
            api,
            source_service_id=source_service_id,
            target_service_id=target_service_id,
            template_ids=template_ids,
            apply=True,
            on_result=on_result,
        )
    except Exception as exc:
        record["outcome"], record["error"] = "error", redact_error_message(str(exc))
        rewrite_json_artifact(path, record)
        raise
    record["outcome"] = "failed" if any(r.status == "failed" for r in results) else "completed"
    rewrite_json_artifact(path, record)
    return results, path
