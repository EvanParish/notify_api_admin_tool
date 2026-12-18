from __future__ import annotations

import asyncio
import inspect
import logging
import time
import uuid
from typing import Any

import httpx
import jwt
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

# Default HTTP request timeout (seconds). Overridable per-client and via config.
DEFAULT_REQUEST_TIMEOUT = 30.0


def _service_id_from_retry(retry_state) -> str | None:
    """Best-effort extraction of a ``service_id`` argument from the retried call."""
    fn = getattr(retry_state, "fn", None)
    if fn is None:
        return None
    try:
        bound = inspect.signature(fn).bind_partial(*retry_state.args, **retry_state.kwargs)
    except (TypeError, ValueError):
        return None
    value = bound.arguments.get("service_id")
    return str(value) if value is not None else None


def _log_before_retry(retry_state) -> None:
    """Log transient HTTP failures (timeouts, connection errors) with service context."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    fn_name = getattr(getattr(retry_state, "fn", None), "__name__", "request")
    service_id = _service_id_from_retry(retry_state)
    url = None
    request = getattr(exc, "_request", None)
    if request is not None:
        url = getattr(request, "url", None)
    logger.warning(
        "Retrying %s (attempt %d) after %s%s%s",
        fn_name,
        retry_state.attempt_number,
        type(exc).__name__ if exc is not None else "error",
        f" for service {service_id}" if service_id else "",
        f" [{url}]" if url is not None else "",
    )


# Retry decorator for transient network errors
http_retry = retry(
    retry=retry_if_exception_type(
        (
            httpx.ReadError,
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
        )
    ),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    before_sleep=_log_before_retry,
    reraise=True,
)

# Retries only failures that provably never reached the server, so it is safe to apply to
# non-idempotent writes. ReadError and ReadTimeout are deliberately excluded: the request
# may have succeeded server-side, and retrying would hit a unique constraint as a 409.
http_retry_connect_only = retry(
    retry=retry_if_exception_type(
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
        )
    ),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    before_sleep=_log_before_retry,
    reraise=True,
)


class NotificationAPI:
    async def get_services(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def update_service(
        self,
        service_id: str,
        message_limit: int | None = None,
        rate_limit: int | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def get_service(self, service_id: str) -> dict[str, Any]:
        raise NotImplementedError

    async def update_service_permissions(self, service_id: str, permissions: list[str]) -> dict[str, Any]:
        raise NotImplementedError

    async def get_templates(self, service_id: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def get_template(self, service_id: str, template_id: str) -> dict[str, Any]:
        raise NotImplementedError

    async def create_template(self, service_id: str, body: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    async def redact_template(self, service_id: str, template_id: str) -> None:
        raise NotImplementedError

    async def get_api_keys(self, service_id: str, include_revoked: bool = False) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def create_api_key(
        self,
        service_id: str,
        name: str,
        key_type: str,
        secret_type: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_api_key_expiry(self, service_id: str, key_id: str, expiry_date: str) -> dict[str, Any]:
        raise NotImplementedError

    async def revoke_api_key(self, service_id: str, key_id: str) -> dict[str, Any]:
        raise NotImplementedError

    async def get_sms_senders(self, service_id: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def create_sms_sender(
        self,
        service_id: str,
        sms_sender: str,
        description: str,
        provider_id: str,
        is_default: bool = False,
        inbound_number_id: str | None = None,
        rate_limit: int | None = None,
        rate_limit_interval: int | None = None,
        sms_sender_specifics: dict | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_sms_sender(
        self,
        service_id: str,
        sms_sender_id: str,
        sms_sender: str | None = None,
        description: str | None = None,
        provider_id: str | None = None,
        is_default: bool | None = None,
        inbound_number_id: str | None = None,
        rate_limit: int | None = None,
        rate_limit_interval: int | None = None,
        sms_sender_specifics: dict | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def get_users(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def get_provider_details(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def update_provider_detail(
        self,
        provider_id: str,
        priority: int | None = None,
        active: bool | None = None,
        load_balancing_weight: int | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def get_communication_items(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def create_communication_item(
        self, name: str, va_profile_item_id: int, default_send_indicator: bool = True
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_template_communication_item(
        self, service_id: str, template_id: str, communication_item_id: str | None
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_template_provider(
        self, service_id: str, template_id: str, provider_id: str | None
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_communication_item(
        self,
        item_id: str,
        name: str | None = None,
        default_send_indicator: bool | None = None,
        va_profile_item_id: int | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def get_service_callbacks(self, service_id: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def create_service_callback(self, service_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    async def update_service_callback(
        self, service_id: str, callback_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def delete_service_callback(self, service_id: str, callback_id: str) -> None:
        raise NotImplementedError

    async def get_inbound_numbers(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def create_inbound_number(
        self,
        number: str,
        provider: str,
        active: bool | None = None,
        auth_parameter: str | None = None,
        self_managed: bool | None = None,
        url_endpoint: str | None = None,
        service_id: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_inbound_number(
        self,
        inbound_number_id: str,
        number: str | None = None,
        provider: str | None = None,
        active: bool | None = None,
        auth_parameter: str | None = None,
        self_managed: bool | None = None,
        url_endpoint: str | None = None,
        service_id: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def send_notification(
        self,
        template_id: str,
        recipient: str,
        personalisation: dict[str, Any],
        api_key: str,
        service_id: str,
        template_type: str,
        sms_sender_id: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def healthcheck(self) -> bool:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


class HttpNotificationAPI(NotificationAPI):
    def __init__(
        self,
        base_url: str,
        basic_username: str | None = None,
        basic_password: str | None = None,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=timeout)
        # notification-api's Basic Auth username IS the platform admin's user id, which is
        # what the template endpoints want as created_by.
        self._admin_user_id = basic_username
        self._basic_auth: httpx.Auth | None = None
        if basic_username and basic_password:
            self._basic_auth = httpx.BasicAuth(basic_username, basic_password)

    @http_retry
    async def get_services(self) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/service", auth=self._basic_auth)
        resp.raise_for_status()
        return resp.json().get("data", [])

    @http_retry
    async def update_service(
        self,
        service_id: str,
        message_limit: int | None = None,
        rate_limit: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if message_limit is not None:
            payload["message_limit"] = message_limit
        if rate_limit is not None:
            payload["rate_limit"] = rate_limit
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def get_service(self, service_id: str) -> dict[str, Any]:
        """Read a single service. The permission editor must never build its proposed
        array from the local cache, which is a possibly-stale sync snapshot."""
        resp = await self.client.get(f"{self.base_url}/service/{service_id}", auth=self._basic_auth)
        resp.raise_for_status()
        result = resp.json()
        return result.get("data", {}) if isinstance(result, dict) else {}

    @http_retry_connect_only
    async def update_service_permissions(self, service_id: str, permissions: list[str]) -> dict[str, Any]:
        """Replace the service's ENTIRE permission set.

        This endpoint is not additive. Any permission omitted from *permissions* is removed
        from the service, and an empty list removes all of them. The body deliberately
        contains only ``permissions``: the runbook forbids sending unrelated service fields
        on a permission change.

        ``http_retry_connect_only`` rather than ``http_retry``: full replacement is
        technically idempotent, but the runbook says not to resend when the outcome is
        unclear, and connect-phase failures are the only class where the request provably
        never landed.
        """
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}",
            json={"permissions": list(permissions)},
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        result = resp.json()
        return result.get("data", {}) if isinstance(result, dict) else {}

    @http_retry
    async def get_templates(self, service_id: str) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/service/{service_id}/template", auth=self._basic_auth)
        resp.raise_for_status()
        return resp.json().get("data", [])

    @http_retry
    async def get_template(self, service_id: str, template_id: str) -> dict[str, Any]:
        resp = await self.client.get(
            f"{self.base_url}/service/{service_id}/template/{template_id}", auth=self._basic_auth
        )
        resp.raise_for_status()
        return resp.json()["data"]

    # Connect-only: with CHECK_TEMPLATE_NAME_EXISTS_ENABLED off, a retry after a lost 201 creates a duplicate.
    @http_retry_connect_only
    async def create_template(self, service_id: str, body: dict[str, Any]) -> dict[str, Any]:
        # created_by is required by the schema; the API overwrites it with the authenticated admin anyway.
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/template",
            json={**body, "created_by": self._admin_user_id},
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()["data"]

    @http_retry  # Idempotent: the API returns 200 without a new version when already redacted.
    async def redact_template(self, service_id: str, template_id: str) -> None:
        # The one update that requires created_by; the API rejects it on every other update.
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/template/{template_id}",
            json={"redact_personalisation": True, "created_by": self._admin_user_id},
            auth=self._basic_auth,
        )
        resp.raise_for_status()

    @http_retry
    async def get_api_keys(self, service_id: str, include_revoked: bool = False) -> list[dict[str, Any]]:
        params = {"include_revoked": "true"} if include_revoked else {}
        resp = await self.client.get(
            f"{self.base_url}/service/{service_id}/api-keys",
            auth=self._basic_auth,
            params=params,
        )
        resp.raise_for_status()
        return resp.json().get("apiKeys", [])

    @http_retry_connect_only
    async def create_api_key(
        self,
        service_id: str,
        name: str,
        key_type: str,
        secret_type: str | None = None,
    ) -> dict[str, Any]:
        """Create an API key.

        Uses ``@http_retry_connect_only``: creating a key is not idempotent, so a
        ``ReadError``/``ReadTimeout`` retry could mint a second key server-side.
        """
        payload: dict[str, Any] = {"name": name, "key_type": key_type}
        if secret_type:
            payload["secret_type"] = secret_type
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/api-key",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def update_api_key_expiry(self, service_id: str, key_id: str, expiry_date: str) -> dict[str, Any]:
        payload = {"expiry_date": expiry_date}
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/api-key/{key_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def revoke_api_key(self, service_id: str, key_id: str) -> dict[str, Any]:
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/api-key/revoke/{key_id}",
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def get_sms_senders(self, service_id: str) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/service/{service_id}/sms-sender", auth=self._basic_auth)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            return payload
        return payload.get("sms_senders") or payload.get("data") or []

    @http_retry
    async def create_sms_sender(
        self,
        service_id: str,
        sms_sender: str,
        description: str,
        provider_id: str,
        is_default: bool = False,
        inbound_number_id: str | None = None,
        rate_limit: int | None = None,
        rate_limit_interval: int | None = None,
        sms_sender_specifics: dict | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sms_sender": sms_sender,
            "description": description,
            "provider_id": provider_id,
            "is_default": is_default,
        }
        if inbound_number_id is not None:
            payload["inbound_number_id"] = inbound_number_id
        if rate_limit is not None:
            payload["rate_limit"] = rate_limit
        if rate_limit_interval is not None:
            payload["rate_limit_interval"] = rate_limit_interval
        if sms_sender_specifics is not None:
            payload["sms_sender_specifics"] = sms_sender_specifics
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/sms-sender",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def update_sms_sender(
        self,
        service_id: str,
        sms_sender_id: str,
        sms_sender: str | None = None,
        description: str | None = None,
        provider_id: str | None = None,
        is_default: bool | None = None,
        inbound_number_id: str | None = None,
        rate_limit: int | None = None,
        rate_limit_interval: int | None = None,
        sms_sender_specifics: dict | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if sms_sender is not None:
            payload["sms_sender"] = sms_sender
        if description is not None:
            payload["description"] = description
        if provider_id is not None:
            payload["provider_id"] = provider_id
        if is_default is not None:
            payload["is_default"] = is_default
        if inbound_number_id is not None:
            payload["inbound_number_id"] = inbound_number_id
        if rate_limit is not None:
            payload["rate_limit"] = rate_limit
        if rate_limit_interval is not None:
            payload["rate_limit_interval"] = rate_limit_interval
        if sms_sender_specifics is not None:
            payload["sms_sender_specifics"] = sms_sender_specifics
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/sms-sender/{sms_sender_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def get_users(self) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/user", auth=self._basic_auth)
        resp.raise_for_status()
        payload = resp.json()
        # sync_users prunes cached users missing from this list, so anything but the complete list must raise.
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Unexpected /user response shape; refusing to treat it as the full user list")
        if (payload.get("links") or {}).get("next"):
            raise ValueError("/user response is paginated; pagination is not supported")
        return payload["data"]

    @http_retry
    async def get_provider_details(self) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/provider-details", auth=self._basic_auth)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            return payload
        return payload.get("provider_details") or payload.get("data") or []

    @http_retry
    async def update_provider_detail(
        self,
        provider_id: str,
        priority: int | None = None,
        active: bool | None = None,
        load_balancing_weight: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if priority is not None:
            payload["priority"] = priority
        if active is not None:
            payload["active"] = active
        if load_balancing_weight is not None:
            payload["load_balancing_weight"] = load_balancing_weight
        resp = await self.client.post(
            f"{self.base_url}/provider-details/{provider_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def get_communication_items(self) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/communication-item", auth=self._basic_auth)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            return payload
        return payload.get("data") or []

    # No @http_retry: a retried POST after a lost 201 would hit the unique constraints and report a false failure.
    async def create_communication_item(
        self, name: str, va_profile_item_id: int, default_send_indicator: bool = True
    ) -> dict[str, Any]:
        resp = await self.client.post(
            f"{self.base_url}/communication-item",
            json={
                "name": name,
                "va_profile_item_id": va_profile_item_id,
                "default_send_indicator": default_send_indicator,
            },
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry  # Idempotent: a retry after a lost 200 is a server-side no-op and writes no extra version.
    async def update_template_communication_item(
        self, service_id: str, template_id: str, communication_item_id: str | None
    ) -> dict[str, Any]:
        # Body must hold only this key: the API drops other changes when reply_to is present,
        # and rejects created_by.
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/template/{template_id}",
            json={"communication_item_id": communication_item_id},
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry  # Idempotent, same as update_template_communication_item.
    async def update_template_provider(
        self, service_id: str, template_id: str, provider_id: str | None
    ) -> dict[str, Any]:
        # Body holds only this key, for the same reasons as update_template_communication_item.
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/template/{template_id}",
            json={"provider_id": provider_id},
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def update_communication_item(
        self,
        item_id: str,
        name: str | None = None,
        default_send_indicator: bool | None = None,
        va_profile_item_id: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        if default_send_indicator is not None:
            payload["default_send_indicator"] = default_send_indicator
        if va_profile_item_id is not None:
            payload["va_profile_item_id"] = va_profile_item_id
        resp = await self.client.patch(
            f"{self.base_url}/communication-item/{item_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def get_service_callbacks(self, service_id: str) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/service/{service_id}/callback", auth=self._basic_auth)
        resp.raise_for_status()
        return resp.json().get("data", [])

    @http_retry_connect_only
    async def create_service_callback(self, service_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a service callback.

        Decorated with ``@http_retry_connect_only`` rather than ``@http_retry``. Creates are
        not idempotent, so only failures that provably never reached the server are retried.
        ``httpx.ReadError`` and ``httpx.ReadTimeout`` are excluded: the request was already
        sent, so it may have succeeded server-side, and a retry would come back as a
        misleading 409 from the service_id/callback_type unique constraint. Connect-phase
        failures carry no such risk and are worth retrying.
        """
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/callback",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        result = resp.json()
        return result["data"] if isinstance(result, dict) and "data" in result else result

    @http_retry
    async def update_service_callback(
        self, service_id: str, callback_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Update a service callback. The API uses POST here, not PUT or PATCH."""
        resp = await self.client.post(
            f"{self.base_url}/service/{service_id}/callback/{callback_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        result = resp.json()
        return result["data"] if isinstance(result, dict) and "data" in result else result

    @http_retry
    async def delete_service_callback(self, service_id: str, callback_id: str) -> None:
        """Delete a service callback. Returns 204 with an empty body, so never parse JSON."""
        resp = await self.client.delete(
            f"{self.base_url}/service/{service_id}/callback/{callback_id}",
            auth=self._basic_auth,
        )
        resp.raise_for_status()

    @http_retry
    async def get_inbound_numbers(self) -> list[dict[str, Any]]:
        resp = await self.client.get(f"{self.base_url}/inbound-number", auth=self._basic_auth)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            return payload
        return payload.get("data") or []

    @http_retry
    async def create_inbound_number(
        self,
        number: str,
        provider: str,
        active: bool | None = None,
        auth_parameter: str | None = None,
        self_managed: bool | None = None,
        url_endpoint: str | None = None,
        service_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "number": number,
            "provider": provider,
        }
        if active is not None:
            payload["active"] = active
        if auth_parameter is not None:
            payload["auth_parameter"] = auth_parameter
        if self_managed is not None:
            payload["self_managed"] = self_managed
        if url_endpoint is not None:
            payload["url_endpoint"] = url_endpoint
        if service_id is not None:
            payload["service_id"] = service_id
        resp = await self.client.post(
            f"{self.base_url}/inbound-number",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        result = resp.json()
        return result.get("data") or result

    @http_retry
    async def update_inbound_number(
        self,
        inbound_number_id: str,
        number: str | None = None,
        provider: str | None = None,
        active: bool | None = None,
        auth_parameter: str | None = None,
        self_managed: bool | None = None,
        url_endpoint: str | None = None,
        service_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if number is not None:
            payload["number"] = number
        if provider is not None:
            payload["provider"] = provider
        if active is not None:
            payload["active"] = active
        if auth_parameter is not None:
            payload["auth_parameter"] = auth_parameter
        if self_managed is not None:
            payload["self_managed"] = self_managed
        if url_endpoint is not None:
            payload["url_endpoint"] = url_endpoint
        if service_id is not None:
            payload["service_id"] = service_id
        resp = await self.client.post(
            f"{self.base_url}/inbound-number/{inbound_number_id}",
            json=payload,
            auth=self._basic_auth,
        )
        resp.raise_for_status()
        result = resp.json()
        return result.get("data") or result

    @http_retry
    async def send_notification(
        self,
        template_id: str,
        recipient: str,
        personalisation: dict[str, Any],
        api_key: str,
        service_id: str,
        template_type: str,
        sms_sender_id: str | None = None,
    ) -> dict[str, Any]:
        token = self._make_jwt(service_id, api_key)
        headers = {"Authorization": f"Bearer {token}"}
        payload: dict[str, Any] = {
            "template_id": template_id,
            "personalisation": personalisation,
        }
        if template_type == "email":
            payload["email_address"] = recipient
            endpoint = "/v2/notifications/email"
        else:
            payload["phone_number"] = recipient
            endpoint = "/v2/notifications/sms"
            if sms_sender_id:
                payload["sms_sender_id"] = sms_sender_id

        resp = await self.client.post(f"{self.base_url}{endpoint}", json=payload, headers=headers)
        resp.raise_for_status()
        return resp.json()

    @http_retry
    async def healthcheck(self) -> bool:
        try:
            resp = await self.client.get(f"{self.base_url}/_status", auth=self._basic_auth)
            resp.raise_for_status()
            return True
        except Exception:
            return False

    async def aclose(self) -> None:
        await self.client.aclose()

    def _make_jwt(self, service_id: str, secret: str) -> str:
        now = int(time.time())
        payload = {"iss": service_id, "iat": now}
        token = jwt.encode(payload, secret, algorithm="HS256", headers={"typ": "JWT", "alg": "HS256"})
        return token


class MockNotificationAPI(NotificationAPI):
    # Stand-ins for the values a real service callback row would already hold. Mirrors
    # NOTIFICATION_STATUS_TYPES_COMPLETED / SERVICE_CALLBACK_TYPES / CALLBACK_CHANNEL_TYPES
    # in notification-api. Duplicated rather than imported from app.ui.callback_helpers so
    # the API layer stays free of UI imports; tests assert the two stay in sync.
    _CALLBACK_STATUSES = (
        "sent",
        "delivered",
        "failed",
        "temporary-failure",
        "permanent-failure",
        "returned-letter",
        "cancelled",
    )
    _CALLBACK_TYPE = "delivery_status"
    _CALLBACK_CHANNEL = "webhook"
    _CALLBACK_URL = "https://example.com/callback"
    _NOT_SUPPLIED = object()

    _DEFAULT_SERVICE_PERMISSIONS = ("email", "sms")
    # Class-level on purpose. build_api_client returns a NEW MockNotificationAPI per call,
    # and the permission flow spans several calls (read, re-read, update, verify). Instance
    # state would make mock mode report a verification mismatch on every change.
    # tests/conftest.py resets this between tests.
    _PERMISSION_STORE: dict[str, list[str]] = {}

    @classmethod
    def reset_permission_store(cls) -> None:
        cls._PERMISSION_STORE.clear()

    def __init__(self) -> None:
        self._sleep = 0.1

    async def get_services(self) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "id": "svc-1",
                "name": "Test Service",
                "active": True,
                "restricted": False,
                "limit": 1000,
                "created_at": "2024-01-01T00:00:00Z",
                "updated_at": "2024-01-02T00:00:00Z",
            }
        ]

    async def update_service(
        self,
        service_id: str,
        message_limit: int | None = None,
        rate_limit: int | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "data": {
                "id": service_id,
                "message_limit": message_limit,
                "rate_limit": rate_limit,
            }
        }

    async def get_service(self, service_id: str) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": service_id,
            "name": "Test Service",
            "active": True,
            "restricted": False,
            "permissions": list(self._PERMISSION_STORE.get(service_id, self._DEFAULT_SERVICE_PERMISSIONS)),
        }

    async def update_service_permissions(self, service_id: str, permissions: list[str]) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        type(self)._PERMISSION_STORE[service_id] = list(permissions)
        return {
            "id": service_id,
            "name": "Test Service",
            "permissions": list(permissions),
        }

    async def get_templates(self, service_id: str) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "id": "tmpl-email-1",
                "service": service_id,
                "name": "Welcome Email",
                "type": "email",
                "content": "Hello ((first_name)), welcome to our service.",
                "subject": "Welcome, ((first_name))!",
                "version": 1,
                "communication_item_id": "00dfc28c-e229-4cc3-b691-8ffadaba1c72",
            },
            {
                "id": "tmpl-sms-1",
                "service": service_id,
                "name": "Alert SMS",
                "type": "sms",
                "content": "Hi ((name)), your code is ((code)).",
                "subject": None,
                "version": 1,
                "communication_item_id": None,
            },
        ]

    async def get_template(self, service_id: str, template_id: str) -> dict[str, Any]:
        for tmpl in await self.get_templates(service_id):
            if tmpl["id"] == template_id:
                # The single-template GET returns template_type, archived and hidden, unlike the list fixture.
                return {**tmpl, "template_type": tmpl["type"], "archived": False, "hidden": False}
        request = httpx.Request("GET", f"mock://service/{service_id}/template/{template_id}")
        raise httpx.HTTPStatusError("404 Not Found", request=request, response=httpx.Response(404, request=request))

    async def create_template(self, service_id: str, body: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {**body, "id": str(uuid.uuid4()), "service": service_id, "version": 1}

    async def redact_template(self, service_id: str, template_id: str) -> None:
        await asyncio.sleep(self._sleep)

    async def get_api_keys(self, service_id: str, include_revoked: bool = False) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        keys = [
            {
                "id": "key-1",
                "name": "Demo Key",
                "expiry_date": None,
                "created_by": "user-1",
                "last_used_at": None,
            }
        ]
        if include_revoked:
            keys.append(
                {
                    "id": "key-revoked",
                    "name": "Revoked Key",
                    "expiry_date": "2020-01-01",
                    "created_by": "user-1",
                    "last_used_at": None,
                    "revoked": True,
                }
            )
        return keys

    async def create_api_key(
        self,
        service_id: str,
        name: str,
        key_type: str,
        secret_type: str | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {"data": "secret_api_key_1234567890abcdef"}

    async def update_api_key_expiry(self, service_id: str, key_id: str, expiry_date: str) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": key_id,
            "service_id": service_id,
            "expiry_date": expiry_date,
        }

    async def revoke_api_key(self, service_id: str, key_id: str) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {"id": key_id, "service_id": service_id, "revoked": True}

    async def get_sms_senders(self, service_id: str) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "id": "sms-1",
                "service_id": service_id,
                "sms_sender": "+15551234567",
                "is_default": True,
                "archived": False,
                "description": "Default SMS sender",
                "provider_id": "provider-1",
                "provider_name": "Pinpoint",
            }
        ]

    async def create_sms_sender(
        self,
        service_id: str,
        sms_sender: str,
        description: str,
        provider_id: str,
        is_default: bool = False,
        inbound_number_id: str | None = None,
        rate_limit: int | None = None,
        rate_limit_interval: int | None = None,
        sms_sender_specifics: dict | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": "sms-new-123",
            "service_id": service_id,
            "sms_sender": sms_sender,
            "description": description,
            "provider_id": provider_id,
            "is_default": is_default,
            "archived": False,
            "inbound_number_id": inbound_number_id,
            "rate_limit": rate_limit,
            "rate_limit_interval": rate_limit_interval,
            "sms_sender_specifics": sms_sender_specifics,
        }

    async def update_sms_sender(
        self,
        service_id: str,
        sms_sender_id: str,
        sms_sender: str | None = None,
        description: str | None = None,
        provider_id: str | None = None,
        is_default: bool | None = None,
        inbound_number_id: str | None = None,
        rate_limit: int | None = None,
        rate_limit_interval: int | None = None,
        sms_sender_specifics: dict | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": sms_sender_id,
            "service_id": service_id,
            "sms_sender": sms_sender or "+15551234567",
            "description": description,
            "provider_id": provider_id,
            "is_default": is_default,
            "archived": False,
        }

    async def get_users(self) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "additional_information": {},
                "auth_type": "email_auth",
                "blocked": False,
                "current_session_id": None,
                "email_address": "demo.user@example.com",
                "failed_login_count": 0,
                "id": "user-1",
                "identity_provider_user_id": None,
                "logged_in_at": None,
                "mobile_number": None,
                "name": "Demo User",
                "organisations": [],
                "password_changed_at": None,
                "permissions": {},
                "platform_admin": False,
                "services": [],
                "state": "active",
            }
        ]

    async def get_provider_details(self) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "active": False,
                "created_by_name": "Filip Fafara",
                "current_month_billable_sms": 0,
                "display_name": "Govdelivery",
                "id": "5fa26210-93a5-4f10-bf6a-00f2a14a9b4b",
                "identifier": "govdelivery",
                "load_balancing_weight": 0,
                "notification_type": "email",
                "priority": 5,
                "supports_international": False,
                "updated_at": "Mon, 16 Aug 2021 19:38:10 GMT",
            },
            {
                "active": True,
                "created_by_name": "Filip Fafara",
                "current_month_billable_sms": 0,
                "display_name": "AWS SES",
                "id": "4b7d3f9a-ab42-4795-b2ce-28e7c2e2d3f7",
                "identifier": "ses",
                "load_balancing_weight": 100,
                "notification_type": "email",
                "priority": 10,
                "supports_international": False,
                "updated_at": "Mon, 16 Aug 2021 19:39:12 GMT",
            },
        ]

    async def update_provider_detail(
        self,
        provider_id: str,
        priority: int | None = None,
        active: bool | None = None,
        load_balancing_weight: int | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": provider_id,
            "priority": priority,
            "active": active,
            "load_balancing_weight": load_balancing_weight,
        }

    async def get_communication_items(self) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "default_send_indicator": True,
                "id": "00dfc28c-e229-4cc3-b691-8ffadaba1c72",
                "name": "Board of Veterans' Appeals hearing reminder",
                "va_profile_item_id": 1,
            },
            {
                "default_send_indicator": True,
                "id": "8bc5e318-b316-49aa-8cb1-68e48fc3b086",
                "name": "COVID-19 Updates",
                "va_profile_item_id": 2,
            },
        ]

    async def create_communication_item(
        self, name: str, va_profile_item_id: int, default_send_indicator: bool = True
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": str(uuid.uuid4()),
            "name": name,
            "va_profile_item_id": va_profile_item_id,
            "default_send_indicator": default_send_indicator,
        }

    async def update_template_communication_item(
        self, service_id: str, template_id: str, communication_item_id: str | None
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {"data": {"id": template_id, "service": service_id, "communication_item_id": communication_item_id}}

    async def update_template_provider(
        self, service_id: str, template_id: str, provider_id: str | None
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {"data": {"id": template_id, "service": service_id, "provider_id": provider_id}}

    async def update_communication_item(
        self,
        item_id: str,
        name: str | None = None,
        default_send_indicator: bool | None = None,
        va_profile_item_id: int | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": item_id,
            "name": name,
            "default_send_indicator": default_send_indicator,
            "va_profile_item_id": va_profile_item_id,
        }

    async def get_service_callbacks(self, service_id: str) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "id": "cb-1",
                "service_id": service_id,
                "url": "https://example.com/delivery-status",
                "callback_type": "delivery_status",
                "callback_channel": "webhook",
                "created_at": "2024-01-01T00:00:00Z",
                "updated_at": None,
                "updated_by_id": "user-1",
                "notification_statuses": ["delivered", "failed"],
                "include_provider_payload": False,
            },
            {
                "id": "cb-2",
                "service_id": service_id,
                "url": "https://sqs.us-gov-west-1.amazonaws.com/queue/inbound",
                "callback_type": "inbound_sms",
                "callback_channel": "queue",
                "created_at": "2024-02-15T12:00:00Z",
                "updated_at": None,
                "updated_by_id": "user-1",
                "notification_statuses": None,
                "include_provider_payload": False,
            },
        ]

    async def create_service_callback(self, service_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return self._mock_callback_row(
            callback_id=f"cb-{uuid.uuid4().hex[:8]}",
            service_id=service_id,
            payload=payload,
            updated_at=None,
        )

    async def update_service_callback(
        self, service_id: str, callback_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return self._mock_callback_row(
            callback_id=callback_id,
            service_id=service_id,
            payload=payload,
            updated_at="2024-03-01T00:00:00Z",
        )

    @staticmethod
    def _mock_callback_row(
        *,
        callback_id: str,
        service_id: str,
        payload: dict[str, Any],
        updated_at: str | None,
    ) -> dict[str, Any]:
        """Build a complete service callback row the way the real API returns one.

        The real endpoints serialize the persisted row, so every field comes back
        populated regardless of which keys the request body carried. Echoing
        ``payload.get(key)`` instead would return ``None`` for any omitted key --
        notably ``notification_statuses``, which ``build_update_payload`` correctly omits
        when the user does not opt into changing statuses. ``upsert_service_callbacks``
        merges the whole row, so a ``None`` there wipes the cached statuses column.
        """
        cls = MockNotificationAPI
        callback_type = payload.get("callback_type") or cls._CALLBACK_TYPE
        statuses = payload.get("notification_statuses", cls._NOT_SUPPLIED)
        if statuses is cls._NOT_SUPPLIED:
            # Stand in for the stored value. Only delivery_status callbacks persist a
            # status list; the column is NULL for every other type.
            statuses = list(cls._CALLBACK_STATUSES) if callback_type == cls._CALLBACK_TYPE else None
        return {
            "id": callback_id,
            "service_id": service_id,
            "url": payload.get("url") or cls._CALLBACK_URL,
            "callback_type": callback_type,
            "callback_channel": payload.get("callback_channel") or cls._CALLBACK_CHANNEL,
            "created_at": "2024-01-01T00:00:00Z",
            "updated_at": updated_at,
            "updated_by_id": "user-1",
            "notification_statuses": statuses,
            "include_provider_payload": bool(payload.get("include_provider_payload", False)),
        }

    async def delete_service_callback(self, service_id: str, callback_id: str) -> None:
        await asyncio.sleep(self._sleep)

    async def get_inbound_numbers(self) -> list[dict[str, Any]]:
        await asyncio.sleep(self._sleep)
        return [
            {
                "id": "inbound-1",
                "number": "+18337021549",
                "provider": "pinpoint",
                "active": True,
                "self_managed": False,
                "service": {
                    "id": "svc-1",
                    "name": "Test Service",
                },
                "auth_parameter": None,
                "url_endpoint": None,
            },
            {
                "id": "inbound-2",
                "number": "+16506288615",
                "provider": "pinpoint",
                "active": True,
                "self_managed": False,
                "service": None,
                "auth_parameter": "/dev/test/parameter",
                "url_endpoint": "https://staging.api.vetext.va.gov/api/vetext/pub/inbound-message/aws",
            },
        ]

    async def create_inbound_number(
        self,
        number: str,
        provider: str,
        active: bool | None = None,
        auth_parameter: str | None = None,
        self_managed: bool | None = None,
        url_endpoint: str | None = None,
        service_id: str | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": "inbound-new-123",
            "number": number,
            "provider": provider,
            "active": active if active is not None else True,
            "self_managed": self_managed if self_managed is not None else False,
            "auth_parameter": auth_parameter,
            "url_endpoint": url_endpoint,
            "service": {"id": service_id, "name": f"Mock Service {service_id}"} if service_id else None,
        }

    async def update_inbound_number(
        self,
        inbound_number_id: str,
        number: str | None = None,
        provider: str | None = None,
        active: bool | None = None,
        auth_parameter: str | None = None,
        self_managed: bool | None = None,
        url_endpoint: str | None = None,
        service_id: str | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        return {
            "id": inbound_number_id,
            "number": number or "+18337021549",
            "provider": provider or "pinpoint",
            "active": active if active is not None else True,
            "self_managed": self_managed if self_managed is not None else False,
            "auth_parameter": auth_parameter,
            "url_endpoint": url_endpoint,
            "service": {"id": service_id, "name": f"Mock Service {service_id}"} if service_id else None,
        }

    async def send_notification(
        self,
        template_id: str,
        recipient: str,
        personalisation: dict[str, Any],
        api_key: str,
        service_id: str,
        template_type: str,
        sms_sender_id: str | None = None,
    ) -> dict[str, Any]:
        await asyncio.sleep(self._sleep)
        result: dict[str, Any] = {
            "id": "mock-notification-123",
            "template_id": template_id,
            "recipient": recipient,
            "personalisation": personalisation,
            "service_id": service_id,
            "type": template_type,
            "status": "sent",
        }
        if sms_sender_id:
            result["sms_sender_id"] = sms_sender_id
        return result

    async def healthcheck(self) -> bool:
        await asyncio.sleep(self._sleep)
        return True
