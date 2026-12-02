import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.api_client import HttpNotificationAPI, MockNotificationAPI, NotificationAPI
from app.config import DEFAULT_NON_PRODUCTION_ENVIRONMENTS
from app.ui.permission_helpers import ServiceReadError
from app.ui.template_copy_helpers import (
    TEMPLATE_COPIES_DIR,
    CopyResult,
    build_create_body,
    client_base_url,
    copy_block_reason,
    copy_templates,
    execute_copy,
    format_results,
    is_copy_environment,
)

NON_PROD = DEFAULT_NON_PRODUCTION_ENVIRONMENTS


def _http_error(status: int, body: dict | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://dev-api.va.gov/x")
    response = httpx.Response(status, json=body or {}, request=request)
    return httpx.HTTPStatusError(str(status), request=request, response=response)


def _template(tid: str, name: str, template_type: str = "email", **extra) -> dict[str, Any]:
    return {
        "id": tid,
        "name": name,
        "template_type": template_type,
        "content": f"content {name}",
        "subject": f"subject {name}" if template_type == "email" else None,
        "archived": False,
        "hidden": False,
        "version": 3,
        **extra,
    }


class FakeAPI(NotificationAPI):
    """Records every request; *fail* maps (method, template_id) to an exception to raise."""

    def __init__(self, source: dict[str, dict], target_names=(), permissions=("email", "sms"), fail=None):
        self.source = source
        self.target_names = target_names
        self.permissions = list(permissions)
        self.fail = fail or {}
        self.calls: list[tuple] = []

    def _maybe_fail(self, method: str, key: str) -> None:
        exc = self.fail.get((method, key))
        if exc:
            raise exc

    async def get_service(self, service_id):
        self.calls.append(("get_service", service_id))
        return {"id": service_id, "name": "Target", "permissions": self.permissions}

    async def get_templates(self, service_id):
        self.calls.append(("get_templates", service_id))
        return [{"id": f"t-{i}", "name": n} for i, n in enumerate(self.target_names)]

    async def get_template(self, service_id, template_id):
        self.calls.append(("get_template", service_id, template_id))
        self._maybe_fail("get_template", template_id)
        if template_id not in self.source:
            raise _http_error(404, {"message": "No result found"})
        return self.source[template_id]

    async def create_template(self, service_id, body):
        self.calls.append(("create_template", service_id, body))
        self._maybe_fail("create_template", body["name"])
        return {**body, "id": f"new-{body['name']}"}

    async def redact_template(self, service_id, template_id):
        self.calls.append(("redact_template", service_id, template_id))
        self._maybe_fail("redact_template", template_id)

    def creates(self) -> list[dict]:
        return [c[2] for c in self.calls if c[0] == "create_template"]


async def _copy(api, ids, apply=True, **kwargs):
    return await copy_templates(
        api, source_service_id="src", target_service_id="dst", template_ids=ids, apply=apply, **kwargs
    )


# --- guard ---


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ("dev", True),
        ("development", True),
        (" Staging ", True),
        ("stage", True),
        ("perf", False),
        ("prod", False),
        ("production", False),
        ("local", False),
        ("", False),
        (None, False),
    ],
)
def test_is_copy_environment(env, expected):
    assert is_copy_environment(env) is expected


@pytest.mark.parametrize("env", ["perf", "production", "prod", "local", "sandbox", "", None])
def test_guard_refuses_any_environment_not_named_dev_or_staging(env):
    assert "only allowed in dev and staging" in copy_block_reason(env, MockNotificationAPI(), NON_PROD)


def test_guard_refuses_dev_when_it_is_not_declared_non_production():
    assert "NON_PRODUCTION_ENVIRONMENTS" in copy_block_reason("dev", MockNotificationAPI(), {"staging"})


@pytest.mark.parametrize("env", ["dev", "development", "staging", "stage"])
def test_guard_allows_mock_api(env):
    assert copy_block_reason(env, MockNotificationAPI(), NON_PROD) is None


@pytest.mark.parametrize(
    ("env", "base_url"),
    [
        ("development", "https://dev-api.va.gov/vanotify"),
        ("dev", "https://dev.api.notifications.va.gov"),
        ("staging", "https://staging-api.va.gov/vanotify"),
        ("stage", "HTTPS://STAGING.API.NOTIFICATIONS.VA.GOV"),
    ],
)
def test_guard_allows_real_dev_and_staging_hosts(env, base_url):
    assert copy_block_reason(env, HttpNotificationAPI(base_url), NON_PROD) is None


@pytest.mark.parametrize(
    ("env", "base_url"),
    [
        ("dev", "https://api.va.gov/vanotify"),  # dev label pointed at production
        ("staging", "https://api.notifications.va.gov"),
        ("dev", "https://sandbox-api.va.gov/vanotify"),  # perf
        ("dev", "https://staging-api.va.gov/vanotify"),  # wrong environment's host
        ("dev", "http://dev-api.va.gov/vanotify"),  # not https
        ("dev", "http://localhost:6011"),  # a tunnelled production API answers here
        ("dev", "https://dev-api.va.gov@api.va.gov/vanotify"),  # userinfo trick
        ("dev", "https://dev-api.va.gov.evil.example"),
        ("dev", "https://dev-api.va.gov:notaport"),  # unparseable
        ("dev", " https://dev-api.va.gov"),
    ],
)
def test_guard_refuses_any_other_host(env, base_url):
    reason = copy_block_reason(env, HttpNotificationAPI(base_url), NON_PROD)
    assert reason is not None
    assert "only runs against https://" in reason


def test_guard_refuses_a_client_with_no_base_url():
    assert copy_block_reason("dev", NotificationAPI(), NON_PROD) is not None


def test_client_base_url():
    assert client_base_url(HttpNotificationAPI("https://dev-api.va.gov/vanotify/")) == "https://dev-api.va.gov/vanotify"
    assert client_base_url(MockNotificationAPI()) == "(mock API)"


# --- copy logic ---


def test_build_create_body_copies_only_allowlisted_non_null_fields():
    source = _template(
        "s1", "Name", provider_id=None, reply_to_email="r@va.gov", folder="f", redact_personalisation=True
    )
    source["communication_item_id"] = "ci-1"
    assert build_create_body(source, "dst") == {
        "name": "Name",
        "template_type": "email",
        "content": "content Name",
        "subject": "subject Name",
        "communication_item_id": "ci-1",
        "reply_to_email": "r@va.gov",
        "service": "dst",
    }


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"template_ids": []}, "No templates"),
        ({"target_service_id": "src"}, "must differ"),
        ({"template_ids": ["../../organisation/x"]}, "unsafe"),
        ({"target_service_id": "a/b"}, "unsafe"),
    ],
)
async def test_copy_rejects_bad_input_before_any_request(kwargs, message):
    api = FakeAPI({})
    args = {"source_service_id": "src", "target_service_id": "dst", "template_ids": ["s1"], "apply": True, **kwargs}
    with pytest.raises(ValueError, match=message):
        await copy_templates(api, **args)
    assert api.calls == []


async def test_copy_refuses_a_target_read_without_permissions():
    api = FakeAPI({})

    async def no_permissions(service_id):
        return {"id": service_id}

    api.get_service = no_permissions
    with pytest.raises(ServiceReadError):
        await _copy(api, ["s1"])


async def test_dry_run_plans_and_skips_without_writing():
    api = FakeAPI(
        {
            "ok": _template("ok", "Fresh", folder="f1", redact_personalisation=True),
            "arch": _template("arch", "A", archived=True),
            "hid": _template("hid", "H", hidden=True),
            "letter": _template("letter", "L", "letter"),
            "sms": _template("sms", "Text", "sms"),
            "taken": _template("taken", "  existing NAME "),
            "dupe": _template("dupe", "fresh"),
        },
        target_names=["Existing name"],
        permissions=["email"],
    )
    seen: list[str] = []
    results = await _copy(
        api,
        ["ok", "arch", "hid", "letter", "sms", "taken", "dupe", "ok"],
        apply=False,
        on_result=lambda r: seen.append(r.source_template_id),
    )

    by_id = {r.source_template_id: r for r in results}
    assert seen == ["ok", "arch", "hid", "letter", "sms", "taken", "dupe"]  # de-duplicated
    assert by_id["ok"].status == "planned"
    assert by_id["ok"].warnings == [
        "source is in a folder; the copy will be at the root",
        "source has redact_personalisation=true; the copy will be redacted",
    ]
    assert by_id["arch"].reason == "source template is archived"
    assert by_id["hid"].reason == "source template is hidden"
    assert by_id["letter"].reason == "unsupported template_type 'letter'"
    assert by_id["sms"].reason == "target service lacks 'sms' permission"
    assert "name already exists" in by_id["taken"].reason
    assert "earlier in this batch" in by_id["dupe"].reason
    assert {r.status for r in results if r.source_template_id != "ok"} == {"skipped"}
    assert api.creates() == []


async def test_apply_creates_redacts_and_keeps_going_after_http_errors():
    api = FakeAPI(
        {
            "plain": _template("plain", "Plain"),
            "red": _template("red", "Red", redact_personalisation=True),
            "bad": _template("bad", "Bad"),
            "redfail": _template("redfail", "RedFail", redact_personalisation=True),
        },
        fail={
            ("create_template", "Bad"): _http_error(400, {"errors": [{"message": "content too long"}]}),
            ("redact_template", "new-RedFail"): _http_error(500),
        },
    )
    results = await _copy(api, ["plain", "missing", "red", "bad", "redfail"])
    by_id = {r.source_template_id: r for r in results}

    assert by_id["plain"].status == "created"
    assert by_id["plain"].new_template_id == "new-Plain"
    assert by_id["plain"].created["service"] == "dst"
    assert by_id["plain"].redacted is False
    assert by_id["missing"].status == "failed"
    assert by_id["missing"].reason.startswith("read failed:")
    assert by_id["red"].status == "created"
    assert by_id["red"].redacted is True
    assert by_id["bad"].status == "failed"
    assert by_id["bad"].reason == "create failed: content too long"
    assert by_id["bad"].created is None
    assert by_id["redfail"].status == "failed"
    assert "CREATED BUT NOT REDACTED" in by_id["redfail"].reason
    assert by_id["redfail"].created is not None  # still cached: it exists
    assert ("redact_template", "dst", "new-Red") in api.calls
    assert api.creates()[0] == build_create_body(api.source["plain"], "dst")


async def test_apply_stops_the_batch_on_a_transport_error():
    api = FakeAPI(
        {"a": _template("a", "A"), "b": _template("b", "B"), "c": _template("c", "C")},
        fail={("create_template", "B"): httpx.ReadTimeout("timed out")},
    )
    seen: list[CopyResult] = []
    results = await _copy(api, ["a", "b", "c"], on_result=seen.append)

    assert [r.status for r in results] == ["created", "failed"]
    assert "batch stopped on ReadTimeout" in results[1].reason
    assert "may have landed" in results[1].reason
    assert seen == results
    assert ("get_template", "src", "c") not in api.calls


async def test_mock_api_dry_run_skips_names_the_mock_target_already_has():
    results = await copy_templates(
        MockNotificationAPI(),
        source_service_id="svc-1",
        target_service_id="svc-2",
        template_ids=["tmpl-email-1", "tmpl-sms-1"],
        apply=False,
    )
    assert [r.status for r in results] == ["skipped", "skipped"]


def test_format_results():
    results = [
        CopyResult("s1", "Welcome", "email", "created", new_template_id="n1", warnings=["in a folder"]),
        CopyResult("s2", status="failed", reason="read failed: HTTP 404"),
        CopyResult("s3", "Other", "sms", "created", new_template_id="n3"),
    ]
    assert format_results(results).splitlines() == [
        "[CREATED] email 'Welcome' -> n1",
        "    ! in a folder",
        "[FAILED] ? 's2' (read failed: HTTP 404)",
        "[CREATED] sms 'Other' -> n3",
        "created: 2, failed: 1",
    ]


# --- audit ---


async def test_execute_copy_writes_the_audit_before_the_first_create(tmp_path):
    api = FakeAPI({"a": _template("a", "A"), "b": _template("b", "B")})
    directory = str(tmp_path / "copies")
    seen_on_disk: list[dict] = []
    original_create = api.create_template

    async def create_and_snapshot(service_id, body):
        (path,) = (tmp_path / "copies").iterdir()
        seen_on_disk.append(json.loads(path.read_text()))
        return await original_create(service_id, body)

    api.create_template = create_and_snapshot
    results, path = await execute_copy(
        api,
        environment="dev",
        source_service_id="src",
        target_service_id="dst",
        template_ids=["a", "b"],
        directory=directory,
    )

    assert seen_on_disk[0]["outcome"] == "attempted"
    assert seen_on_disk[0]["results"] == []
    assert len(seen_on_disk[1]["results"]) == 1  # rewritten after each template
    record = json.loads(Path(path).read_text())
    assert record["outcome"] == "completed"
    assert record["base_url"] == "(mock API)"
    assert record["environment"] == "dev"
    assert record["template_ids"] == ["a", "b"]
    assert [(r["source_template_id"], r["new_template_id"]) for r in record["results"]] == [
        ("a", "new-A"),
        ("b", "new-B"),
    ]
    assert "created" not in record["results"][0]  # template content is not audited
    assert [r.status for r in results] == ["created", "created"]


async def test_execute_copy_marks_failed_outcome(tmp_path):
    api = FakeAPI({"a": _template("a", "A")}, fail={("create_template", "A"): _http_error(400)})
    _, path = await execute_copy(
        api,
        environment="dev",
        source_service_id="src",
        target_service_id="dst",
        template_ids=["a"],
        directory=str(tmp_path),
    )
    assert json.loads(Path(path).read_text())["outcome"] == "failed"


async def test_execute_copy_records_and_reraises_an_aborting_error(tmp_path):
    api = FakeAPI({})

    async def boom(service_id):
        raise httpx.ConnectError("password=hunter2 refused")

    api.get_service = boom
    with pytest.raises(httpx.ConnectError):
        await execute_copy(
            api,
            environment="dev",
            source_service_id="src",
            target_service_id="dst",
            template_ids=["a"],
            directory=str(tmp_path),
        )
    (path,) = tmp_path.iterdir()
    record = json.loads(path.read_text())
    assert record["outcome"] == "error"
    assert "hunter2" not in record["error"]


def test_audit_directory_default():
    assert TEMPLATE_COPIES_DIR == "data/template_copies"
