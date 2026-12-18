import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import tenacity

from app.api_client import HttpNotificationAPI, MockNotificationAPI, NotificationAPI
from app.ui.callback_helpers import COMPLETED_NOTIFICATION_STATUSES

# HS256 keys under 32 bytes trigger PyJWT's InsecureKeyLengthWarning. Real service API
# secrets are UUIDs (36 chars), so test secrets match that length.
TEST_JWT_SECRET = "00000000-0000-4000-8000-000000000000"


@pytest.mark.asyncio
async def test_mock_api_get_services():
    api = MockNotificationAPI()
    services = await api.get_services()

    assert len(services) == 1
    assert services[0]["id"] == "svc-1"
    assert services[0]["name"] == "Test Service"
    assert services[0]["active"] is True


@pytest.mark.asyncio
async def test_mock_api_get_templates():
    api = MockNotificationAPI()
    templates = await api.get_templates("svc-1")

    assert len(templates) == 2
    email_template = next(t for t in templates if t["type"] == "email")
    sms_template = next(t for t in templates if t["type"] == "sms")

    assert email_template["id"] == "tmpl-email-1"
    assert email_template["name"] == "Welcome Email"
    assert email_template["subject"] == "Welcome, ((first_name))!"

    assert sms_template["id"] == "tmpl-sms-1"
    assert sms_template["name"] == "Alert SMS"


@pytest.mark.asyncio
async def test_mock_api_get_api_keys():
    api = MockNotificationAPI()
    keys = await api.get_api_keys("svc-1")

    assert len(keys) == 1
    assert keys[0]["id"] == "key-1"
    assert keys[0]["name"] == "Demo Key"


@pytest.mark.asyncio
async def test_mock_api_get_api_keys_include_revoked():
    api = MockNotificationAPI()
    keys = await api.get_api_keys("svc-1", include_revoked=True)

    assert len(keys) == 2
    revoked = next(k for k in keys if k["id"] == "key-revoked")
    assert revoked["revoked"] is True


@pytest.mark.asyncio
async def test_mock_api_create_api_key():
    api = MockNotificationAPI()
    result = await api.create_api_key("svc-1", "New Key", "normal")

    assert result["data"] == "secret_api_key_1234567890abcdef"


@pytest.mark.asyncio
async def test_mock_api_update_api_key_expiry():
    api = MockNotificationAPI()
    result = await api.update_api_key_expiry("svc-1", "key-1", "2026-04-08")

    assert result["id"] == "key-1"
    assert result["expiry_date"] == "2026-04-08"


@pytest.mark.asyncio
async def test_mock_api_update_provider_detail():
    api = MockNotificationAPI()
    result = await api.update_provider_detail(
        provider_id="prov-1",
        priority=10,
        active=True,
        load_balancing_weight=50,
    )

    assert result["id"] == "prov-1"
    assert result["priority"] == 10
    assert result["active"] is True
    assert result["load_balancing_weight"] == 50


@pytest.mark.asyncio
async def test_mock_api_update_service():
    api = MockNotificationAPI()
    result = await api.update_service(
        service_id="svc-1",
        message_limit=5000,
        rate_limit=100,
    )

    assert result["data"]["id"] == "svc-1"
    assert result["data"]["message_limit"] == 5000
    assert result["data"]["rate_limit"] == 100


@pytest.mark.asyncio
async def test_mock_api_update_communication_item():
    api = MockNotificationAPI()
    result = await api.update_communication_item(
        item_id="comm-1",
        name="Test Item",
        default_send_indicator=True,
        va_profile_item_id=5,
    )

    assert result["id"] == "comm-1"
    assert result["name"] == "Test Item"
    assert result["default_send_indicator"] is True
    assert result["va_profile_item_id"] == 5


@pytest.mark.asyncio
async def test_mock_api_revoke_api_key():
    api = MockNotificationAPI()
    result = await api.revoke_api_key("svc-1", "key-1")

    assert result["id"] == "key-1"
    assert result["revoked"] is True


@pytest.mark.asyncio
async def test_mock_api_get_sms_senders():
    api = MockNotificationAPI()
    result = await api.get_sms_senders("svc-1")

    assert len(result) == 1
    assert result[0]["id"] == "sms-1"
    assert result[0]["sms_sender"] == "+15551234567"
    assert result[0]["is_default"] is True


@pytest.mark.asyncio
async def test_mock_api_create_sms_sender():
    api = MockNotificationAPI()
    result = await api.create_sms_sender(
        service_id="svc-1",
        sms_sender="+15559876543",
        description="New SMS sender",
        provider_id="provider-1",
        is_default=False,
        rate_limit=100,
    )

    assert result["id"] == "sms-new-123"
    assert result["sms_sender"] == "+15559876543"
    assert result["description"] == "New SMS sender"
    assert result["provider_id"] == "provider-1"
    assert result["is_default"] is False
    assert result["rate_limit"] == 100


@pytest.mark.asyncio
async def test_mock_api_update_sms_sender():
    api = MockNotificationAPI()
    result = await api.update_sms_sender(
        service_id="svc-1",
        sms_sender_id="sms-1",
        sms_sender="+15551111111",
        description="Updated description",
        is_default=True,
    )

    assert result["id"] == "sms-1"
    assert result["sms_sender"] == "+15551111111"
    assert result["description"] == "Updated description"
    assert result["is_default"] is True


@pytest.mark.asyncio
async def test_mock_api_send_notification():
    api = MockNotificationAPI()
    result = await api.send_notification(
        template_id="tmpl-1",
        recipient="user@example.com",
        personalisation={"name": "John"},
        api_key="test-key",
        service_id="svc-1",
        template_type="email",
    )

    assert result["id"] == "mock-notification-123"
    assert result["template_id"] == "tmpl-1"
    assert result["recipient"] == "user@example.com"
    assert result["personalisation"] == {"name": "John"}
    assert result["status"] == "sent"
    assert "sms_sender_id" not in result


@pytest.mark.asyncio
async def test_mock_api_send_notification_with_sms_sender():
    api = MockNotificationAPI()
    result = await api.send_notification(
        template_id="tmpl-2",
        recipient="1234567890",
        personalisation={"code": "ABC"},
        api_key="test-key",
        service_id="svc-1",
        template_type="sms",
        sms_sender_id="sender-456",
    )

    assert result["id"] == "mock-notification-123"
    assert result["template_id"] == "tmpl-2"
    assert result["recipient"] == "1234567890"
    assert result["sms_sender_id"] == "sender-456"
    assert result["status"] == "sent"


@pytest.mark.asyncio
async def test_mock_api_healthcheck():
    api = MockNotificationAPI()
    result = await api.healthcheck()
    assert result is True


def test_http_api_initialization():
    api = HttpNotificationAPI(
        base_url="https://api.example.com/",
        basic_username="user",
        basic_password="pass",
        timeout=15.0,
    )

    assert api.base_url == "https://api.example.com"
    assert api._basic_auth is not None
    assert api.client.timeout.read == 15.0


def test_http_api_initialization_no_auth():
    api = HttpNotificationAPI(base_url="https://api.example.com")
    assert api._basic_auth is None


@pytest.mark.asyncio
async def test_http_api_get_services():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "svc-1", "name": "Service"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        services = await api.get_services()

        mock_get.assert_called_once_with("https://api.example.com/service", auth=None)
        assert len(services) == 1
        assert services[0]["id"] == "svc-1"


@pytest.mark.asyncio
async def test_http_api_get_templates():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "tmpl-1", "name": "Template"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        templates = await api.get_templates("svc-1")

        mock_get.assert_called_once_with("https://api.example.com/service/svc-1/template", auth=None)
        assert len(templates) == 1


@pytest.mark.asyncio
async def test_http_api_get_api_keys():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"apiKeys": [{"id": "key-1"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        keys = await api.get_api_keys("svc-1")

        mock_get.assert_called_once_with("https://api.example.com/service/svc-1/api-keys", auth=None, params={})
        assert len(keys) == 1


@pytest.mark.asyncio
async def test_http_api_get_api_keys_include_revoked():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"apiKeys": [{"id": "key-1"}, {"id": "key-2", "revoked": True}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        keys = await api.get_api_keys("svc-1", include_revoked=True)

        mock_get.assert_called_once_with(
            "https://api.example.com/service/svc-1/api-keys",
            auth=None,
            params={"include_revoked": "true"},
        )
        assert len(keys) == 2


@pytest.mark.asyncio
async def test_http_api_create_api_key():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": "secret_api_key_1234567890abcdef"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_api_key("svc-1", "New Key", "normal")

        mock_post.assert_called_once_with(
            "https://api.example.com/service/svc-1/api-key",
            json={"name": "New Key", "key_type": "normal"},
            auth=None,
        )
        assert result["data"] == "secret_api_key_1234567890abcdef"


@pytest.mark.asyncio
async def test_http_api_update_api_key_expiry():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "key-1"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_api_key_expiry("svc-1", "key-1", "2026-04-08")

        mock_post.assert_called_once_with(
            "https://api.example.com/service/svc-1/api-key/key-1",
            json={"expiry_date": "2026-04-08"},
            auth=None,
        )
        assert result["data"]["id"] == "key-1"


@pytest.mark.asyncio
async def test_http_api_update_provider_detail():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "prov-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_provider_detail(
            "prov-1",
            priority=10,
            active=True,
            load_balancing_weight=50,
        )

        mock_post.assert_called_once_with(
            "https://api.example.com/provider-details/prov-1",
            json={"priority": 10, "active": True, "load_balancing_weight": 50},
            auth=None,
        )
        assert result["id"] == "prov-1"


@pytest.mark.asyncio
async def test_http_api_update_provider_detail_partial():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "prov-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_provider_detail("prov-1", priority=15)

        mock_post.assert_called_once_with(
            "https://api.example.com/provider-details/prov-1",
            json={"priority": 15},
            auth=None,
        )
        assert result["id"] == "prov-1"


@pytest.mark.asyncio
async def test_http_api_update_service():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "svc-1"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_service(
            "svc-1",
            message_limit=5000,
            rate_limit=100,
        )

        mock_post.assert_called_once_with(
            "https://api.example.com/service/svc-1",
            json={"message_limit": 5000, "rate_limit": 100},
            auth=None,
        )
        assert result["data"]["id"] == "svc-1"


@pytest.mark.asyncio
async def test_http_api_update_service_partial():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "svc-1"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_service("svc-1", message_limit=3000)

        mock_post.assert_called_once_with(
            "https://api.example.com/service/svc-1",
            json={"message_limit": 3000},
            auth=None,
        )
        assert result["data"]["id"] == "svc-1"


@pytest.mark.asyncio
async def test_http_api_update_communication_item():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "comm-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "patch", return_value=mock_response) as mock_patch:
        result = await api.update_communication_item(
            "comm-1",
            name="Test Item",
            default_send_indicator=True,
            va_profile_item_id=5,
        )

        mock_patch.assert_called_once_with(
            "https://api.example.com/communication-item/comm-1",
            json={
                "name": "Test Item",
                "default_send_indicator": True,
                "va_profile_item_id": 5,
            },
            auth=None,
        )
        assert result["id"] == "comm-1"


@pytest.mark.asyncio
async def test_http_api_update_communication_item_partial():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "comm-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "patch", return_value=mock_response) as mock_patch:
        result = await api.update_communication_item("comm-1", name="Updated Name")

        mock_patch.assert_called_once_with(
            "https://api.example.com/communication-item/comm-1",
            json={"name": "Updated Name"},
            auth=None,
        )
        assert result["id"] == "comm-1"


@pytest.mark.asyncio
async def test_http_api_revoke_api_key():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "key-1"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.revoke_api_key("svc-1", "key-1")

        mock_post.assert_called_once_with(
            "https://api.example.com/service/svc-1/api-key/revoke/key-1",
            auth=None,
        )
        assert result["data"]["id"] == "key-1"


@pytest.mark.asyncio
async def test_http_api_send_notification_email():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "notif-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.send_notification(
            template_id="tmpl-1",
            recipient="user@example.com",
            personalisation={"name": "John"},
            api_key=TEST_JWT_SECRET,
            service_id="svc-1",
            template_type="email",
        )

        assert result["id"] == "notif-1"
        assert mock_post.called
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/v2/notifications/email"
        payload = call_args[1]["json"]
        assert payload["template_id"] == "tmpl-1"
        assert payload["email_address"] == "user@example.com"
        assert payload["personalisation"] == {"name": "John"}


@pytest.mark.asyncio
async def test_http_api_send_notification_sms():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "notif-2"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.send_notification(
            template_id="tmpl-2",
            recipient="1234567890",
            personalisation={"code": "1234"},
            api_key=TEST_JWT_SECRET,
            service_id="svc-1",
            template_type="sms",
        )

        assert result["id"] == "notif-2"
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/v2/notifications/sms"
        payload = call_args[1]["json"]
        assert payload["phone_number"] == "1234567890"
        assert "sms_sender_id" not in payload


@pytest.mark.asyncio
async def test_http_api_send_notification_sms_with_sender():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "notif-3"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.send_notification(
            template_id="tmpl-2",
            recipient="1234567890",
            personalisation={"code": "1234"},
            api_key=TEST_JWT_SECRET,
            service_id="svc-1",
            template_type="sms",
            sms_sender_id="sender-123",
        )

        assert result["id"] == "notif-3"
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/v2/notifications/sms"
        payload = call_args[1]["json"]
        assert payload["phone_number"] == "1234567890"
        assert payload["sms_sender_id"] == "sender-123"


@pytest.mark.asyncio
async def test_http_api_healthcheck_success():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.healthcheck()
        assert result is True


@pytest.mark.asyncio
async def test_http_api_healthcheck_failure():
    api = HttpNotificationAPI("https://api.example.com")

    with patch.object(api.client, "get", side_effect=Exception("Connection failed")):
        result = await api.healthcheck()
        assert result is False


def test_http_api_make_jwt():
    api = HttpNotificationAPI("https://api.example.com")

    service_id = "test-service-123"
    secret = TEST_JWT_SECRET

    token = api._make_jwt(service_id, secret)

    assert isinstance(token, str)
    assert len(token) > 0

    # Decode and verify
    import jwt

    decoded = jwt.decode(token, secret, algorithms=["HS256"])
    assert decoded["iss"] == service_id
    assert "iat" in decoded


def test_http_api_make_jwt_timing():
    api = HttpNotificationAPI("https://api.example.com")

    before = int(time.time())
    token = api._make_jwt("svc-1", TEST_JWT_SECRET)
    after = int(time.time())

    import jwt

    decoded = jwt.decode(token, TEST_JWT_SECRET, algorithms=["HS256"])

    assert before <= decoded["iat"] <= after


@pytest.mark.asyncio
async def test_http_api_with_basic_auth():
    api = HttpNotificationAPI(
        base_url="https://api.example.com",
        basic_username="admin",
        basic_password="pass123",
    )

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": []}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        await api.get_services()

        call_args = mock_get.call_args
        assert call_args[1]["auth"] is not None
        assert isinstance(call_args[1]["auth"], httpx.BasicAuth)


# --- Base class NotImplementedError tests ---


@pytest.mark.asyncio
async def test_base_api_get_services_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_services()


@pytest.mark.asyncio
async def test_base_api_get_templates_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_templates("svc-1")


@pytest.mark.asyncio
async def test_base_api_get_api_keys_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_api_keys("svc-1")


@pytest.mark.asyncio
async def test_base_api_create_api_key_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.create_api_key("svc-1", "name", "normal")


@pytest.mark.asyncio
async def test_base_api_update_api_key_expiry_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.update_api_key_expiry("svc-1", "key-1", "2026-01-01")


@pytest.mark.asyncio
async def test_base_api_revoke_api_key_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.revoke_api_key("svc-1", "key-1")


@pytest.mark.asyncio
async def test_base_api_get_sms_senders_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_sms_senders("svc-1")


@pytest.mark.asyncio
async def test_base_api_create_sms_sender_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.create_sms_sender("svc-1", "+155512345", "desc", "prov-1")


@pytest.mark.asyncio
async def test_base_api_update_sms_sender_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.update_sms_sender("svc-1", "sms-1", sms_sender="+155512345")


@pytest.mark.asyncio
async def test_base_api_get_users_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_users()


@pytest.mark.asyncio
async def test_base_api_get_provider_details_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_provider_details()


@pytest.mark.asyncio
async def test_base_api_get_communication_items_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_communication_items()


@pytest.mark.asyncio
async def test_base_api_send_notification_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.send_notification("t", "r", {}, "k", "s", "email")


@pytest.mark.asyncio
async def test_base_api_healthcheck_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.healthcheck()


@pytest.mark.asyncio
async def test_base_api_aclose_noop():
    api = NotificationAPI()
    await api.aclose()  # Should not raise


# --- create_api_key with secret_type ---


@pytest.mark.asyncio
async def test_http_api_create_api_key_with_secret_type():
    api = HttpNotificationAPI("https://api.example.com")

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": "secret_key"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_api_key("svc-1", "Key", "normal", secret_type="app")

        mock_post.assert_called_once_with(
            "https://api.example.com/service/svc-1/api-key",
            json={"name": "Key", "key_type": "normal", "secret_type": "app"},
            auth=None,
        )
        assert result["data"] == "secret_key"


# --- get_sms_senders response formats ---


@pytest.mark.asyncio
async def test_http_api_get_sms_senders_direct_list():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = [{"id": "s1"}]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_sms_senders("svc-1")
        assert result == [{"id": "s1"}]


@pytest.mark.asyncio
async def test_http_api_get_sms_senders_sms_senders_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"sms_senders": [{"id": "s2"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_sms_senders("svc-1")
        assert result == [{"id": "s2"}]


@pytest.mark.asyncio
async def test_http_api_get_sms_senders_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "s3"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_sms_senders("svc-1")
        assert result == [{"id": "s3"}]


@pytest.mark.asyncio
async def test_http_api_create_sms_sender():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "sms-new", "sms_sender": "+15559876543"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_sms_sender(
            service_id="svc-1",
            sms_sender="+15559876543",
            description="Test sender",
            provider_id="prov-1",
            is_default=True,
            rate_limit=100,
            rate_limit_interval=60,
        )

        assert result["id"] == "sms-new"
        assert mock_post.called
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/service/svc-1/sms-sender"
        payload = call_args[1]["json"]
        assert payload["sms_sender"] == "+15559876543"
        assert payload["description"] == "Test sender"
        assert payload["provider_id"] == "prov-1"
        assert payload["is_default"] is True
        assert payload["rate_limit"] == 100
        assert payload["rate_limit_interval"] == 60


@pytest.mark.asyncio
async def test_http_api_create_sms_sender_minimal():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "sms-new"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_sms_sender(
            service_id="svc-1",
            sms_sender="+15559876543",
            description="Test sender",
            provider_id="prov-1",
        )

        assert result["id"] == "sms-new"
        payload = mock_post.call_args[1]["json"]
        assert "rate_limit" not in payload
        assert "rate_limit_interval" not in payload
        assert "inbound_number_id" not in payload
        assert "sms_sender_specifics" not in payload


@pytest.mark.asyncio
async def test_http_api_create_sms_sender_with_specifics():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "sms-new"}
    mock_response.raise_for_status = MagicMock()

    sender_specifics = {"messaging_service_sid": "MG0000000000000000000000"}
    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_sms_sender(
            service_id="svc-1",
            sms_sender="+15559876543",
            description="Test sender",
            provider_id="prov-1",
            sms_sender_specifics=sender_specifics,
        )

        assert result["id"] == "sms-new"
        payload = mock_post.call_args[1]["json"]
        assert payload["sms_sender_specifics"] == sender_specifics


@pytest.mark.asyncio
async def test_http_api_update_sms_sender():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "sms-1", "sms_sender": "+15551111111"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_sms_sender(
            service_id="svc-1",
            sms_sender_id="sms-1",
            sms_sender="+15551111111",
            description="Updated",
            is_default=True,
        )

        assert result["id"] == "sms-1"
        assert mock_post.called
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/service/svc-1/sms-sender/sms-1"
        payload = call_args[1]["json"]
        assert payload["sms_sender"] == "+15551111111"
        assert payload["description"] == "Updated"
        assert payload["is_default"] is True


@pytest.mark.asyncio
async def test_http_api_update_sms_sender_partial():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "sms-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.update_sms_sender(
            service_id="svc-1",
            sms_sender_id="sms-1",
            is_default=False,
        )

        payload = mock_post.call_args[1]["json"]
        assert payload == {"is_default": False}
        assert "sms_sender" not in payload
        assert "description" not in payload


@pytest.mark.asyncio
async def test_http_api_update_sms_sender_with_specifics():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "sms-1"}
    mock_response.raise_for_status = MagicMock()

    sender_specifics = {"messaging_service_sid": "MG1111111111111111111111"}
    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.update_sms_sender(
            service_id="svc-1",
            sms_sender_id="sms-1",
            sms_sender_specifics=sender_specifics,
        )

        payload = mock_post.call_args[1]["json"]
        assert payload["sms_sender_specifics"] == sender_specifics


# --- get_users response formats ---


@pytest.mark.asyncio
async def test_http_api_get_users_direct_list():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = [{"id": "u1"}]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_users()
        assert result == [{"id": "u1"}]


@pytest.mark.asyncio
async def test_http_api_get_users_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "u2"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_users()
        assert result == [{"id": "u2"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"result": "error", "message": "boom"},
        "not json object",
        {"data": [{"id": "u1"}], "links": {"next": "/user?page=2"}},
    ],
)
async def test_http_api_get_users_rejects_incomplete_response(payload):
    # sync prunes users missing from this list, so a partial or unrecognized body must not look like "no users".
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = payload
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response), pytest.raises(ValueError):
        await api.get_users()


@pytest.mark.asyncio
async def test_http_api_get_users_accepts_empty_data_and_last_page():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [], "links": {}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        assert await api.get_users() == []


# --- get_provider_details response formats ---


@pytest.mark.asyncio
async def test_http_api_get_provider_details_direct_list():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = [{"id": "p1"}]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_provider_details()
        assert result == [{"id": "p1"}]


@pytest.mark.asyncio
async def test_http_api_get_provider_details_provider_details_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"provider_details": [{"id": "p2"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_provider_details()
        assert result == [{"id": "p2"}]


@pytest.mark.asyncio
async def test_http_api_get_provider_details_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "p3"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_provider_details()
        assert result == [{"id": "p3"}]


# --- get_communication_items response formats ---


@pytest.mark.asyncio
async def test_http_api_get_communication_items_direct_list():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = [{"id": "c1"}]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_communication_items()
        assert result == [{"id": "c1"}]


@pytest.mark.asyncio
async def test_http_api_get_communication_items_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "c2"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_communication_items()
        assert result == [{"id": "c2"}]


# --- get_inbound_numbers ---


@pytest.mark.asyncio
async def test_base_api_get_inbound_numbers_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_inbound_numbers()


@pytest.mark.asyncio
async def test_mock_api_get_inbound_numbers():
    api = MockNotificationAPI()
    numbers = await api.get_inbound_numbers()
    assert len(numbers) == 2
    assert numbers[0]["id"] == "inbound-1"
    assert numbers[0]["number"] == "+18337021549"
    assert numbers[1]["service"] is None


@pytest.mark.asyncio
async def test_http_api_get_inbound_numbers_direct_list():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = [{"id": "n1"}]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_inbound_numbers()
        assert result == [{"id": "n1"}]


@pytest.mark.asyncio
async def test_http_api_get_inbound_numbers_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"id": "n2"}]}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        result = await api.get_inbound_numbers()
        assert result == [{"id": "n2"}]


# --- get_service_callbacks ---


@pytest.mark.asyncio
async def test_base_api_get_service_callbacks_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_service_callbacks("svc-1")


@pytest.mark.asyncio
async def test_mock_api_get_service_callbacks():
    api = MockNotificationAPI()
    callbacks = await api.get_service_callbacks("svc-1")
    assert len(callbacks) == 2
    assert callbacks[0]["id"] == "cb-1"
    assert callbacks[0]["callback_type"] == "delivery_status"
    assert callbacks[0]["callback_channel"] == "webhook"
    assert callbacks[1]["callback_type"] == "inbound_sms"
    assert callbacks[1]["callback_channel"] == "queue"


@pytest.mark.asyncio
async def test_http_api_get_service_callbacks():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": [
            {
                "id": "cb-1",
                "service_id": "svc-1",
                "url": "https://example.com/callback",
                "callback_type": "delivery_status",
                "callback_channel": "webhook",
            }
        ]
    }
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        result = await api.get_service_callbacks("svc-1")
        assert result == [
            {
                "id": "cb-1",
                "service_id": "svc-1",
                "url": "https://example.com/callback",
                "callback_type": "delivery_status",
                "callback_channel": "webhook",
            }
        ]
        mock_get.assert_called_once_with(
            "https://api.example.com/service/svc-1/callback",
            auth=api._basic_auth,
        )


@pytest.mark.asyncio
async def test_base_api_create_service_callback_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.create_service_callback("svc-1", {})


@pytest.mark.asyncio
async def test_base_api_update_service_callback_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.update_service_callback("svc-1", "cb-1", {})


@pytest.mark.asyncio
async def test_base_api_delete_service_callback_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.delete_service_callback("svc-1", "cb-1")


@pytest.mark.asyncio
async def test_http_api_create_service_callback():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "cb-new", "url": "https://example.com/cb"}}
    mock_response.raise_for_status = MagicMock()
    payload = {
        "url": "https://example.com/cb",
        "callback_type": "delivery_status",
        "callback_channel": "webhook",
        "bearer_token": "a-token-long-enough",
    }

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_service_callback("svc-1", payload)

    assert result == {"id": "cb-new", "url": "https://example.com/cb"}
    call_args = mock_post.call_args
    assert call_args[0][0] == "https://api.example.com/service/svc-1/callback"
    assert call_args[1]["json"] == payload


@pytest.mark.asyncio
async def test_http_api_create_service_callback_unwrapped_response():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "cb-new"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response):
        result = await api.create_service_callback("svc-1", {"url": "https://e.com"})

    assert result == {"id": "cb-new"}


@pytest.mark.asyncio
async def test_http_api_create_service_callback_empty_data_returns_empty_dict():
    # ``result.get("data") or result`` would return the WRAPPER here because {} is falsy.
    # Unwrapping must be presence-based, not truthiness-based.
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response):
        result = await api.create_service_callback("svc-1", {"url": "https://e.com"})

    assert result == {}


@pytest.mark.asyncio
async def test_http_api_update_service_callback():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "cb-1", "url": "https://example.com/new"}}
    mock_response.raise_for_status = MagicMock()
    payload = {"url": "https://example.com/new", "include_provider_payload": False}

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_service_callback("svc-1", "cb-1", payload)

    assert result == {"id": "cb-1", "url": "https://example.com/new"}
    call_args = mock_post.call_args
    assert call_args[0][0] == "https://api.example.com/service/svc-1/callback/cb-1"
    assert call_args[1]["json"] == payload


@pytest.mark.asyncio
async def test_http_api_update_service_callback_empty_data_returns_empty_dict():
    # Same presence-vs-truthiness trap as create: {"data": {}} must unwrap to {}.
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response):
        result = await api.update_service_callback("svc-1", "cb-1", {"url": "https://e.com"})

    assert result == {}


@pytest.mark.asyncio
async def test_http_api_update_service_callback_unwrapped_response():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"id": "cb-1"}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response):
        result = await api.update_service_callback("svc-1", "cb-1", {"url": "https://e.com"})

    assert result == {"id": "cb-1"}


@pytest.mark.asyncio
async def test_http_api_delete_service_callback():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "delete", return_value=mock_response) as mock_delete:
        result = await api.delete_service_callback("svc-1", "cb-1")

    assert result is None
    mock_delete.assert_called_once_with(
        "https://api.example.com/service/svc-1/callback/cb-1",
        auth=api._basic_auth,
    )
    mock_response.raise_for_status.assert_called_once()
    # A 204 has no body -- parsing it would raise.
    mock_response.json.assert_not_called()


@pytest.mark.asyncio
async def test_mock_api_create_service_callback():
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.create_service_callback(
        "svc-1", {"url": "https://example.com/cb", "callback_type": "complaint", "callback_channel": "queue"}
    )
    assert result["service_id"] == "svc-1"
    assert result["url"] == "https://example.com/cb"
    assert result["callback_type"] == "complaint"
    assert result["id"]
    assert "bearer_token" not in result


@pytest.mark.asyncio
async def test_mock_api_update_service_callback():
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.update_service_callback("svc-1", "cb-1", {"url": "https://example.com/updated"})
    assert result["id"] == "cb-1"
    assert result["service_id"] == "svc-1"
    assert result["url"] == "https://example.com/updated"
    assert "bearer_token" not in result


@pytest.mark.asyncio
async def test_mock_api_update_service_callback_omitting_statuses_does_not_return_none():
    # build_update_payload omits notification_statuses when the user does not opt into
    # changing them. upsert_service_callbacks merges the whole returned row, so a None
    # here would wipe the cached statuses column and blank the table cell.
    api = MockNotificationAPI()
    api._sleep = 0
    payload = {"url": "https://example.com/updated", "include_provider_payload": False}
    assert "notification_statuses" not in payload
    result = await api.update_service_callback("svc-1", "cb-1", payload)
    assert result["notification_statuses"] is not None
    assert result["notification_statuses"] == list(COMPLETED_NOTIFICATION_STATUSES)


@pytest.mark.asyncio
async def test_mock_api_update_service_callback_echoes_supplied_statuses():
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.update_service_callback(
        "svc-1",
        "cb-1",
        {"url": "https://example.com/updated", "notification_statuses": ["delivered"]},
    )
    assert result["notification_statuses"] == ["delivered"]


@pytest.mark.asyncio
async def test_mock_api_update_service_callback_returns_a_complete_row():
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.update_service_callback("svc-1", "cb-1", {})
    assert None not in [result[key] for key in ("id", "service_id", "url", "callback_type", "callback_channel")]
    assert result["include_provider_payload"] is False
    assert result["updated_at"]


@pytest.mark.asyncio
async def test_mock_api_create_service_callback_defaults_statuses_for_delivery_status():
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.create_service_callback(
        "svc-1", {"url": "https://example.com/cb", "callback_type": "delivery_status"}
    )
    assert result["notification_statuses"] == list(COMPLETED_NOTIFICATION_STATUSES)


@pytest.mark.asyncio
async def test_mock_api_create_service_callback_leaves_statuses_null_for_non_delivery_status():
    # The real API stores NULL here for complaint/inbound_sms callbacks, so a defaulted
    # list would be a less faithful mock, not a safer one.
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.create_service_callback(
        "svc-1",
        {"url": "https://example.com/cb", "callback_type": "complaint", "callback_channel": "queue"},
    )
    assert result["notification_statuses"] is None


@pytest.mark.asyncio
async def test_mock_api_create_service_callback_returns_a_complete_row_for_empty_payload():
    api = MockNotificationAPI()
    api._sleep = 0
    result = await api.create_service_callback("svc-1", {})
    assert None not in [result[key] for key in ("id", "service_id", "url", "callback_type", "callback_channel")]
    assert result["url"].startswith("https://")
    assert result["updated_at"] is None


def test_mock_api_service_callback_statuses_match_the_shared_constant():
    # Duplicated in api_client to keep the API layer free of UI imports; this catches drift.
    assert MockNotificationAPI._CALLBACK_STATUSES == COMPLETED_NOTIFICATION_STATUSES


@pytest.mark.asyncio
async def test_mock_api_delete_service_callback():
    api = MockNotificationAPI()
    api._sleep = 0
    assert await api.delete_service_callback("svc-1", "cb-1") is None


def _retry_predicate_matches(fn, exc: BaseException) -> bool:
    """Ask a tenacity-wrapped function's retry predicate whether it would retry ``exc``.

    ``fn.retry`` is the ``AsyncRetrying`` object tenacity attaches to the wrapper, and
    ``fn.retry.retry`` is the predicate. Feeding it a real ``RetryCallState`` exercises the
    configured policy rather than just asserting a decorator attribute exists.
    """
    state = tenacity.RetryCallState(retry_object=fn.retry, fn=fn, args=(), kwargs={})
    state.set_exception((type(exc), exc, exc.__traceback__))
    return bool(fn.retry.retry(state))


def test_service_callback_write_retry_policies_are_asymmetric():
    """Pin the create/update/delete retry asymmetry.

    Creating a callback is NOT idempotent -- the API enforces a unique constraint on
    (service_id, callback_type), so a create that succeeded server-side but failed while
    reading the response would be retried straight into a misleading 409. Connect-phase
    failures (ConnectError/ConnectTimeout) provably never reached the server, so retrying
    those is safe and worth doing. Hence create gets ``http_retry_connect_only``.

    Update and delete are idempotent, so they keep the full ``http_retry`` policy, which
    also covers ReadError and ReadTimeout.

    If you "tidied up" the decorators and landed here: putting ``http_retry`` back on
    create reintroduces spurious 409s on flaky networks. Don't.
    """
    create = HttpNotificationAPI.create_service_callback
    update = HttpNotificationAPI.update_service_callback
    delete = HttpNotificationAPI.delete_service_callback

    # All three retry connect-phase failures, which never reach the server.
    for fn in (create, update, delete):
        assert _retry_predicate_matches(fn, httpx.ConnectError("boom")) is True
        assert _retry_predicate_matches(fn, httpx.ConnectTimeout("boom")) is True

    # Only create refuses to retry request-already-sent failures.
    assert _retry_predicate_matches(create, httpx.ReadTimeout("boom")) is False
    assert _retry_predicate_matches(create, httpx.ReadError("boom")) is False

    for fn in (update, delete):
        assert _retry_predicate_matches(fn, httpx.ReadTimeout("boom")) is True
        assert _retry_predicate_matches(fn, httpx.ReadError("boom")) is True


@pytest.mark.asyncio
async def test_http_api_create_inbound_number():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-new", "number": "+12025551212"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_inbound_number(
            number="+12025551212",
            provider="pinpoint",
            active=True,
            self_managed=False,
        )

        assert result["id"] == "inbound-new"
        assert mock_post.called
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/inbound-number"
        payload = call_args[1]["json"]
        assert payload["number"] == "+12025551212"
        assert payload["provider"] == "pinpoint"
        assert payload["active"] is True
        assert payload["self_managed"] is False


@pytest.mark.asyncio
async def test_http_api_create_inbound_number_minimal():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-new"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.create_inbound_number(
            number="+12025551212",
            provider="pinpoint",
        )

        assert result["id"] == "inbound-new"
        payload = mock_post.call_args[1]["json"]
        assert "active" not in payload
        assert "self_managed" not in payload
        assert "auth_parameter" not in payload
        assert "url_endpoint" not in payload


@pytest.mark.asyncio
async def test_http_api_update_inbound_number():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-1", "number": "+12025559999"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_inbound_number(
            inbound_number_id="inbound-1",
            number="+12025559999",
            active=False,
        )

        assert result["id"] == "inbound-1"
        assert mock_post.called
        call_args = mock_post.call_args
        assert call_args[0][0] == "https://api.example.com/inbound-number/inbound-1"
        payload = call_args[1]["json"]
        assert payload["number"] == "+12025559999"
        assert payload["active"] is False


@pytest.mark.asyncio
async def test_http_api_update_inbound_number_partial():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-1"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.update_inbound_number(
            inbound_number_id="inbound-1",
            active=True,
        )

        payload = mock_post.call_args[1]["json"]
        assert payload == {"active": True}
        assert "number" not in payload
        assert "provider" not in payload
        assert "service_id" not in payload


@pytest.mark.asyncio
async def test_http_api_create_inbound_number_with_service_id():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-new"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.create_inbound_number(
            number="+12025551212",
            provider="pinpoint",
            service_id="svc-1",
        )

        payload = mock_post.call_args[1]["json"]
        assert payload["service_id"] == "svc-1"


@pytest.mark.asyncio
async def test_http_api_create_inbound_number_omits_null_service_id():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-new"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.create_inbound_number(
            number="+12025551212",
            provider="pinpoint",
        )

        payload = mock_post.call_args[1]["json"]
        assert payload == {"number": "+12025551212", "provider": "pinpoint"}


@pytest.mark.asyncio
async def test_http_api_update_inbound_number_with_service_id():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "inbound-1"}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.update_inbound_number(
            inbound_number_id="inbound-1",
            service_id="svc-2",
        )

        payload = mock_post.call_args[1]["json"]
        assert payload == {"service_id": "svc-2"}


@pytest.mark.asyncio
async def test_mock_api_create_inbound_number():
    api = MockNotificationAPI()
    result = await api.create_inbound_number(
        number="+12025551212",
        provider="pinpoint",
        active=True,
        self_managed=False,
    )

    assert result["id"] == "inbound-new-123"
    assert result["number"] == "+12025551212"
    assert result["provider"] == "pinpoint"


@pytest.mark.asyncio
async def test_mock_api_create_inbound_number_echoes_supplied_service():
    api = MockNotificationAPI()
    result = await api.create_inbound_number(
        number="+12025551212",
        provider="pinpoint",
        service_id="svc-1",
    )

    assert result["service"] == {"id": "svc-1", "name": "Mock Service svc-1"}


@pytest.mark.asyncio
async def test_mock_api_create_inbound_number_without_service_id_returns_no_service():
    api = MockNotificationAPI()
    result = await api.create_inbound_number(
        number="+12025551212",
        provider="pinpoint",
    )

    assert result["service"] is None


@pytest.mark.asyncio
async def test_mock_api_update_inbound_number():
    api = MockNotificationAPI()
    result = await api.update_inbound_number(
        inbound_number_id="inbound-1",
        number="+12025559999",
        active=False,
    )

    assert result["id"] == "inbound-1"
    assert result["number"] == "+12025559999"
    assert result["active"] is False


@pytest.mark.asyncio
async def test_mock_api_update_inbound_number_echoes_supplied_service():
    api = MockNotificationAPI()
    result = await api.update_inbound_number(
        inbound_number_id="inbound-1",
        service_id="svc-1",
    )

    assert result["service"] == {"id": "svc-1", "name": "Mock Service svc-1"}


@pytest.mark.asyncio
async def test_mock_api_update_inbound_number_without_service_id_returns_no_service():
    # Unlike update_service_callback, returning None for an omitted key is safe here
    # because this return value never reaches the cache.  Both UI call sites in
    # inbound_numbers.py bare-await the response and discard it; the cache is updated
    # separately via repository.update_inbound_number.  upsert_inbound_numbers is fed
    # solely from sync's get_inbound_numbers, so this service=None -- which would map
    # to service_id/service_name=None -- never reaches session.merge to blank a
    # cached assignment.
    api = MockNotificationAPI()
    result = await api.update_inbound_number(
        inbound_number_id="inbound-1",
        active=True,
    )

    assert result["service"] is None


@pytest.mark.asyncio
async def test_base_api_create_inbound_number_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.create_inbound_number("+12025551212", "pinpoint")


@pytest.mark.asyncio
async def test_base_api_update_inbound_number_raises():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.update_inbound_number("inbound-1", number="+12025559999")


# --- aclose ---


@pytest.mark.asyncio
async def test_http_api_aclose():
    api = HttpNotificationAPI("https://api.example.com")

    with patch.object(api.client, "aclose", new_callable=AsyncMock) as mock_aclose:
        await api.aclose()
        mock_aclose.assert_called_once()


# --- Retry decorator tests ---


@pytest.mark.asyncio
async def test_http_api_retries_on_read_error():
    """Test that HTTP API retries on transient ReadError."""
    api = HttpNotificationAPI("https://api.example.com")

    call_count = 0

    async def fail_then_succeed(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise httpx.ReadError("Connection reset")
        mock_response = MagicMock()
        mock_response.json.return_value = {"data": [{"id": "svc-1"}]}
        mock_response.raise_for_status = MagicMock()
        return mock_response

    with patch.object(api.client, "get", side_effect=fail_then_succeed):
        result = await api.get_services()

    assert call_count == 3
    assert result == [{"id": "svc-1"}]


@pytest.mark.asyncio
async def test_http_api_retries_on_connect_error():
    """Test that HTTP API retries on ConnectError."""
    api = HttpNotificationAPI("https://api.example.com")

    call_count = 0

    async def fail_then_succeed(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise httpx.ConnectError("Connection refused")
        mock_response = MagicMock()
        mock_response.json.return_value = {"apiKeys": [{"id": "key-1"}]}
        mock_response.raise_for_status = MagicMock()
        return mock_response

    with patch.object(api.client, "get", side_effect=fail_then_succeed):
        result = await api.get_api_keys("svc-1")

    assert call_count == 2
    assert result == [{"id": "key-1"}]


@pytest.mark.asyncio
async def test_http_api_exhausts_retries():
    """Test that HTTP API raises after exhausting retries."""
    api = HttpNotificationAPI("https://api.example.com")

    call_count = 0

    async def always_fail(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        raise httpx.ReadError("Connection permanently broken")

    with patch.object(api.client, "get", side_effect=always_fail):
        with pytest.raises(httpx.ReadError, match="Connection permanently broken"):
            await api.get_services()

    assert call_count == 3  # Default max retries


@pytest.mark.asyncio
async def test_http_api_no_retry_on_http_error():
    """Test that HTTP API does not retry on HTTP status errors."""
    api = HttpNotificationAPI("https://api.example.com")

    call_count = 0

    async def raise_http_error(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        mock_request = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 500
        raise httpx.HTTPStatusError("Server Error", request=mock_request, response=mock_response)

    with patch.object(api.client, "get", side_effect=raise_http_error):
        with pytest.raises(httpx.HTTPStatusError):
            await api.get_services()

    assert call_count == 1  # No retries for HTTP errors


def test_http_api_default_timeout():
    """Default request timeout is the increased 30s value."""
    from app.api_client import DEFAULT_REQUEST_TIMEOUT

    api = HttpNotificationAPI("https://api.example.com")
    assert DEFAULT_REQUEST_TIMEOUT == 30.0
    assert api.client.timeout.read == 30.0


@pytest.mark.asyncio
async def test_retry_log_includes_service_id(caplog):
    """Retry logging includes the service_id for per-service calls like ReadTimeout."""
    api = HttpNotificationAPI("https://api.example.com")

    call_count = 0

    async def fail_then_succeed(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise httpx.ReadTimeout("Read timed out")
        mock_response = MagicMock()
        mock_response.json.return_value = {"apiKeys": [{"id": "key-1"}]}
        mock_response.raise_for_status = MagicMock()
        return mock_response

    with caplog.at_level("WARNING", logger="app.api_client"):
        with patch.object(api.client, "get", side_effect=fail_then_succeed):
            await api.get_api_keys("svc-42")

    messages = [rec.getMessage() for rec in caplog.records]
    assert any("ReadTimeout" in m and "svc-42" in m and "get_api_keys" in m for m in messages)


@pytest.mark.asyncio
async def test_retry_log_without_service_id(caplog):
    """Retry logging still works for calls that have no service_id argument."""
    api = HttpNotificationAPI("https://api.example.com")

    call_count = 0

    async def fail_then_succeed(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise httpx.ReadTimeout("Read timed out")
        mock_response = MagicMock()
        mock_response.json.return_value = {"data": []}
        mock_response.raise_for_status = MagicMock()
        return mock_response

    with caplog.at_level("WARNING", logger="app.api_client"):
        with patch.object(api.client, "get", side_effect=fail_then_succeed):
            await api.get_services()

    messages = [rec.getMessage() for rec in caplog.records]
    assert any("ReadTimeout" in m and "get_services" in m for m in messages)
    assert not any("for service" in m for m in messages)


@pytest.mark.asyncio
async def test_base_api_get_service_not_implemented():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.get_service("svc-1")


@pytest.mark.asyncio
async def test_base_api_update_service_permissions_not_implemented():
    api = NotificationAPI()
    with pytest.raises(NotImplementedError):
        await api.update_service_permissions("svc-1", ["email"])


@pytest.mark.asyncio
async def test_mock_api_get_service_defaults():
    api = MockNotificationAPI()
    service = await api.get_service("svc-1")

    assert service["id"] == "svc-1"
    assert service["name"] == "Test Service"
    assert service["permissions"] == ["email", "sms"]


@pytest.mark.asyncio
async def test_mock_api_update_service_permissions_persists_across_instances():
    # build_api_client returns a NEW client per call, and the dialog flow spans several
    # calls (read, re-read, update, verify). The mock store is class-level so the flow is
    # coherent in mock mode; tests/conftest.py resets it between tests.
    await MockNotificationAPI().update_service_permissions("svc-1", ["email"])
    service = await MockNotificationAPI().get_service("svc-1")

    assert service["permissions"] == ["email"]


@pytest.mark.asyncio
async def test_mock_api_update_service_permissions_can_clear_everything():
    api = MockNotificationAPI()
    result = await api.update_service_permissions("svc-1", [])

    assert result["permissions"] == []
    assert (await api.get_service("svc-1"))["permissions"] == []


@pytest.mark.asyncio
async def test_mock_api_permission_store_is_per_service():
    api = MockNotificationAPI()
    await api.update_service_permissions("svc-1", ["push"])

    assert (await api.get_service("svc-2"))["permissions"] == ["email", "sms"]


@pytest.mark.asyncio
async def test_http_api_get_service():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "svc-1", "name": "VEText", "permissions": ["email"]}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response) as mock_get:
        result = await api.get_service("svc-1")

    assert result == {"id": "svc-1", "name": "VEText", "permissions": ["email"]}
    assert mock_get.call_args[0][0] == "https://api.example.com/service/svc-1"


@pytest.mark.asyncio
async def test_http_api_get_service_missing_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        assert await api.get_service("svc-1") == {}


@pytest.mark.asyncio
async def test_http_api_get_service_non_dict_body():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = ["unexpected"]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "get", return_value=mock_response):
        assert await api.get_service("svc-1") == {}


@pytest.mark.asyncio
async def test_http_api_update_service_permissions_sends_only_permissions():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "svc-1", "permissions": ["email"]}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        result = await api.update_service_permissions("svc-1", ["email"])

    assert result == {"id": "svc-1", "permissions": ["email"]}
    assert mock_post.call_args[0][0] == "https://api.example.com/service/svc-1"
    # The runbook forbids sending unrelated service fields on a permission change.
    assert mock_post.call_args[1]["json"] == {"permissions": ["email"]}


@pytest.mark.asyncio
async def test_http_api_update_service_permissions_sends_empty_array():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"id": "svc-1", "permissions": []}}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response) as mock_post:
        await api.update_service_permissions("svc-1", [])

    # An empty array is a real instruction ("remove everything"), never an omission.
    assert mock_post.call_args[1]["json"] == {"permissions": []}


@pytest.mark.asyncio
async def test_http_api_update_service_permissions_does_not_retry_read_timeouts():
    # A read timeout means the request may have landed. Resending is forbidden by the
    # runbook, so only connect-phase failures are retried.
    api = HttpNotificationAPI("https://api.example.com")

    with patch.object(api.client, "post", side_effect=httpx.ReadTimeout("boom")) as mock_post:
        with pytest.raises(httpx.ReadTimeout):
            await api.update_service_permissions("svc-1", ["email"])

    assert mock_post.call_count == 1


@pytest.mark.asyncio
async def test_http_api_update_service_permissions_missing_data_key():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = {}
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response):
        assert await api.update_service_permissions("svc-1", ["email"]) == {}


@pytest.mark.asyncio
async def test_http_api_update_service_permissions_non_dict_body():
    api = HttpNotificationAPI("https://api.example.com")
    mock_response = MagicMock()
    mock_response.json.return_value = ["unexpected"]
    mock_response.raise_for_status = MagicMock()

    with patch.object(api.client, "post", return_value=mock_response):
        assert await api.update_service_permissions("svc-1", ["email"]) == {}


@pytest.mark.asyncio
async def test_http_api_update_service_permissions_retries_connect_errors():
    """Pin the retry policy's positive half.

    This test and ``test_..._does_not_retry_read_timeouts`` are only meaningful as a pair.
    The negative test alone passes with NO decorator at all, so it cannot distinguish
    "retries only connect failures" from "never retries". This one alone passes with the
    broader ``http_retry``. Together they pin ``http_retry_connect_only`` exactly: connect
    failures provably never reached the server and are safe to resend, while a read timeout
    may have already applied a destructive permission replacement.
    """
    api = HttpNotificationAPI("https://api.example.com")

    with patch.object(api.client, "post", side_effect=httpx.ConnectError("refused")) as mock_post:
        with pytest.raises(httpx.ConnectError):
            await api.update_service_permissions("svc-1", ["email"])

    assert mock_post.call_count == 3  # stop_after_attempt(3)


# --- retry logging helpers ---


def test_service_id_from_retry_without_fn():
    from types import SimpleNamespace

    from app.api_client import _service_id_from_retry

    assert _service_id_from_retry(SimpleNamespace(fn=None, args=(), kwargs={})) is None


def test_service_id_from_retry_unbindable_args():
    from types import SimpleNamespace

    from app.api_client import _service_id_from_retry

    def fn(self, service_id):
        return None

    # More positional args than the signature accepts: bind_partial raises TypeError.
    state = SimpleNamespace(fn=fn, args=(1, 2, 3), kwargs={})
    assert _service_id_from_retry(state) is None


def test_log_before_retry_includes_service_and_url(caplog):
    from types import SimpleNamespace

    from app.api_client import _log_before_retry

    async def get_api_keys(self, service_id):
        return None

    exc = httpx.ConnectTimeout("slow", request=httpx.Request("GET", "https://api.example.com/x"))
    outcome = MagicMock()
    outcome.exception.return_value = exc
    state = SimpleNamespace(fn=get_api_keys, args=(None, "svc-9"), kwargs={}, outcome=outcome, attempt_number=2)
    with caplog.at_level("WARNING", logger="app.api_client"):
        _log_before_retry(state)
    msg = caplog.records[-1].getMessage()
    assert msg == (
        "Retrying get_api_keys (attempt 2) after ConnectTimeout for service svc-9 [https://api.example.com/x]"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("update_service", ("svc-1",)),
        ("update_provider_detail", ("prov-1",)),
        ("update_communication_item", ("item-1",)),
    ],
)
async def test_base_api_update_methods_raise(method, args):
    with pytest.raises(NotImplementedError):
        await getattr(NotificationAPI(), method)(*args)


# --- optional payload fields not covered above ---


def _ok_post_response(body):
    resp = MagicMock()
    resp.json.return_value = body
    resp.raise_for_status = MagicMock()
    return resp


@pytest.mark.asyncio
@pytest.mark.parametrize("comm_id", ["ci-1", None])
async def test_http_api_update_template_communication_item_sends_only_that_key(comm_id):
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "post", return_value=_ok_post_response({"data": {"id": "t1"}})) as mock_post:
        result = await api.update_template_communication_item("svc-1", "t1", comm_id)
    mock_post.assert_called_once_with(
        "https://api.example.com/service/svc-1/template/t1",
        json={"communication_item_id": comm_id},
        auth=None,
    )
    assert result == {"data": {"id": "t1"}}


@pytest.mark.asyncio
async def test_http_api_update_template_communication_item_raises_http_error():
    api = HttpNotificationAPI("https://api.example.com")
    resp = MagicMock()
    resp.raise_for_status.side_effect = httpx.HTTPStatusError("bad", request=MagicMock(), response=MagicMock())
    with patch.object(api.client, "post", return_value=resp), pytest.raises(httpx.HTTPStatusError):
        await api.update_template_communication_item("svc-1", "t1", "ci-1")


@pytest.mark.asyncio
async def test_mock_api_update_template_communication_item():
    result = await MockNotificationAPI().update_template_communication_item("svc-1", "t1", None)
    assert result["data"] == {"id": "t1", "service": "svc-1", "communication_item_id": None}


@pytest.mark.asyncio
async def test_base_api_update_template_communication_item_raises():
    with pytest.raises(NotImplementedError):
        await NotificationAPI().update_template_communication_item("svc-1", "t1", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_id", ["prov-1", None])
async def test_http_api_update_template_provider_sends_only_that_key(provider_id):
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "post", return_value=_ok_post_response({"data": {"id": "t1"}})) as mock_post:
        result = await api.update_template_provider("svc-1", "t1", provider_id)
    mock_post.assert_called_once_with(
        "https://api.example.com/service/svc-1/template/t1",
        json={"provider_id": provider_id},
        auth=None,
    )
    assert result == {"data": {"id": "t1"}}


@pytest.mark.asyncio
async def test_mock_api_update_template_provider():
    result = await MockNotificationAPI().update_template_provider("svc-1", "t1", "prov-1")
    assert result["data"] == {"id": "t1", "service": "svc-1", "provider_id": "prov-1"}


@pytest.mark.asyncio
async def test_base_api_update_template_provider_raises():
    with pytest.raises(NotImplementedError):
        await NotificationAPI().update_template_provider("svc-1", "t1", None)


# --- template copy endpoints ---


@pytest.mark.asyncio
async def test_http_api_get_template():
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "get", return_value=_ok_post_response({"data": {"id": "t1"}})) as mock_get:
        assert await api.get_template("svc-1", "t1") == {"id": "t1"}
    mock_get.assert_called_once_with("https://api.example.com/service/svc-1/template/t1", auth=None)


@pytest.mark.asyncio
async def test_http_api_create_template_sends_admin_user_as_created_by():
    api = HttpNotificationAPI("https://api.example.com", basic_username="admin-uuid", basic_password="pw")
    with patch.object(api.client, "post", return_value=_ok_post_response({"data": {"id": "new"}})) as mock_post:
        assert await api.create_template("svc-2", {"name": "N", "service": "svc-2"}) == {"id": "new"}
    args, kwargs = mock_post.call_args
    assert args == ("https://api.example.com/service/svc-2/template",)
    assert kwargs["json"] == {"name": "N", "service": "svc-2", "created_by": "admin-uuid"}
    assert kwargs["auth"] is api._basic_auth


@pytest.mark.asyncio
async def test_http_api_create_template_does_not_retry_read_timeout():
    # The create may have landed; a retry could make a duplicate when name checks are off.
    api = HttpNotificationAPI("https://api.example.com")
    with (
        patch.object(api.client, "post", side_effect=httpx.ReadTimeout("t")) as mock_post,
        pytest.raises(httpx.ReadTimeout),
    ):
        await api.create_template("svc-2", {"name": "N"})
    assert mock_post.call_count == 1


@pytest.mark.asyncio
async def test_http_api_redact_template_body():
    api = HttpNotificationAPI("https://api.example.com", basic_username="admin-uuid", basic_password="pw")
    with patch.object(api.client, "post", return_value=_ok_post_response(None)) as mock_post:
        assert await api.redact_template("svc-2", "t9") is None
    args, kwargs = mock_post.call_args
    assert args == ("https://api.example.com/service/svc-2/template/t9",)
    assert kwargs["json"] == {"redact_personalisation": True, "created_by": "admin-uuid"}


@pytest.mark.asyncio
async def test_mock_api_get_template():
    tmpl = await MockNotificationAPI().get_template("svc-1", "tmpl-sms-1")
    assert tmpl["template_type"] == "sms"
    assert tmpl["archived"] is False and tmpl["hidden"] is False


@pytest.mark.asyncio
async def test_mock_api_get_template_missing_is_404():
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await MockNotificationAPI().get_template("svc-1", "nope")
    assert excinfo.value.response.status_code == 404


@pytest.mark.asyncio
async def test_mock_api_create_and_redact_template():
    api = MockNotificationAPI()
    created = await api.create_template("svc-2", {"name": "N"})
    assert created["name"] == "N" and created["service"] == "svc-2" and created["id"]
    assert await api.redact_template("svc-2", created["id"]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "args"),
    [("get_template", ("s", "t")), ("create_template", ("s", {})), ("redact_template", ("s", "t"))],
)
async def test_base_api_template_copy_methods_raise(method, args):
    with pytest.raises(NotImplementedError):
        await getattr(NotificationAPI(), method)(*args)


@pytest.mark.asyncio
async def test_http_api_create_communication_item():
    api = HttpNotificationAPI("https://api.example.com")
    body = {"id": "new-id", "name": "Item", "va_profile_item_id": 7, "default_send_indicator": False}
    with patch.object(api.client, "post", return_value=_ok_post_response(body)) as mock_post:
        result = await api.create_communication_item("Item", 7, default_send_indicator=False)
    mock_post.assert_called_once_with(
        "https://api.example.com/communication-item",
        json={"name": "Item", "va_profile_item_id": 7, "default_send_indicator": False},
        auth=None,
    )
    assert result == body


@pytest.mark.asyncio
async def test_http_api_create_communication_item_does_not_retry_timeout():
    # A retried POST after a lost 201 would report a false duplicate error.
    api = HttpNotificationAPI("https://api.example.com")
    with (
        patch.object(api.client, "post", side_effect=httpx.ReadTimeout("t")) as mock_post,
        pytest.raises(httpx.ReadTimeout),
    ):
        await api.create_communication_item("Item", 7)
    assert mock_post.call_count == 1


@pytest.mark.asyncio
async def test_http_api_create_communication_item_raises_http_error():
    api = HttpNotificationAPI("https://api.example.com")
    resp = MagicMock()
    resp.raise_for_status.side_effect = httpx.HTTPStatusError("dup", request=MagicMock(), response=MagicMock())
    with patch.object(api.client, "post", return_value=resp), pytest.raises(httpx.HTTPStatusError):
        await api.create_communication_item("Item", 7)


@pytest.mark.asyncio
async def test_mock_api_create_communication_item():
    result = await MockNotificationAPI().create_communication_item("Item", 3)
    assert result["id"] and result["name"] == "Item"
    assert result["va_profile_item_id"] == 3 and result["default_send_indicator"] is True


@pytest.mark.asyncio
async def test_base_api_create_communication_item_raises():
    with pytest.raises(NotImplementedError):
        await NotificationAPI().create_communication_item("Item", 1)


@pytest.mark.asyncio
async def test_http_api_create_sms_sender_with_inbound_number():
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "post", return_value=_ok_post_response({"id": "s"})) as mock_post:
        await api.create_sms_sender("svc-1", "+15559876543", "d", "prov-1", inbound_number_id="in-1")
    assert mock_post.call_args[1]["json"]["inbound_number_id"] == "in-1"


@pytest.mark.asyncio
async def test_http_api_update_sms_sender_all_optional_fields():
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "post", return_value=_ok_post_response({"id": "s"})) as mock_post:
        await api.update_sms_sender(
            "svc-1", "sms-1", provider_id="prov-2", inbound_number_id="in-2", rate_limit=5, rate_limit_interval=60
        )
    assert mock_post.call_args[1]["json"] == {
        "provider_id": "prov-2",
        "inbound_number_id": "in-2",
        "rate_limit": 5,
        "rate_limit_interval": 60,
    }


@pytest.mark.asyncio
async def test_http_api_create_inbound_number_with_auth_and_endpoint():
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "post", return_value=_ok_post_response({"data": {"id": "n"}})) as mock_post:
        await api.create_inbound_number(
            "+12025551212", "pinpoint", auth_parameter="secret-ref", url_endpoint="https://cb.example"
        )
    payload = mock_post.call_args[1]["json"]
    assert payload["auth_parameter"] == "secret-ref"
    assert payload["url_endpoint"] == "https://cb.example"


@pytest.mark.asyncio
async def test_http_api_update_inbound_number_all_optional_fields():
    api = HttpNotificationAPI("https://api.example.com")
    with patch.object(api.client, "post", return_value=_ok_post_response({"data": {"id": "n"}})) as mock_post:
        await api.update_inbound_number(
            "in-1", provider="twilio", auth_parameter="ref", self_managed=True, url_endpoint="https://cb.example"
        )
    assert mock_post.call_args[1]["json"] == {
        "provider": "twilio",
        "auth_parameter": "ref",
        "self_managed": True,
        "url_endpoint": "https://cb.example",
    }
