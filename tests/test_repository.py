import json
import logging
from datetime import datetime

import pytest
from sqlalchemy import select

from app import repository
from app.crypto import EncryptionManager
from app.db import get_session
from app.models import (
    ApiKey,
    CommunicationItem,
    InboundNumber,
    LocalApiKey,
    ProviderDetail,
    Service,
    ServiceCallback,
    Setting,
    SmsSender,
    Template,
    User,
)
from app.repository import (
    UNASSIGNED_SERVICE_FILTER,
    DbSaltProvider,
    _is_expired,
    add_local_key,
    backfill_local_key_api_ids,
    clear_table_data,
    count_active_api_keys_by_service,
    count_sms_senders_by_service,
    count_templates_by_service,
    delete_service_callback,
    get_secure_setting,
    get_setting,
    link_local_key,
    list_api_keys,
    list_communication_items,
    list_inbound_numbers,
    list_local_keys,
    list_provider_details,
    list_service_callbacks,
    list_services,
    list_sms_senders,
    list_templates,
    list_users,
    mark_api_key_revoked,
    mark_stale_api_keys_revoked,
    migrate_plaintext_users_to_encrypted,
    prune_service_callbacks,
    resolve_local_key,
    set_secure_setting,
    set_setting,
    update_api_key_expiry,
    update_communication_item,
    update_inbound_number,
    update_provider_detail,
    update_service,
    update_sms_sender,
    update_template_communication_item,
    update_template_provider,
    upsert_api_keys,
    upsert_service_callbacks,
    upsert_services,
    upsert_templates,
    upsert_users,
)


@pytest.mark.asyncio
async def test_get_setting_not_exists(initialized_db):
    result = await get_setting("nonexistent_key")
    assert result is None


@pytest.mark.asyncio
async def test_set_and_get_setting(initialized_db):
    await set_setting("test_key", "test_value")
    result = await get_setting("test_key")
    assert result == "test_value"


@pytest.mark.asyncio
async def test_set_setting_update_existing(initialized_db):
    await set_setting("key1", "value1")
    await set_setting("key1", "value2")

    result = await get_setting("key1")
    assert result == "value2"

    # Verify only one record exists
    async with get_session() as session:
        records = (await session.execute(select(Setting).where(Setting.key == "key1"))).scalars().all()
        assert len(records) == 1


@pytest.mark.asyncio
async def test_get_secure_setting_not_exists(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
    result = await get_secure_setting("nonexistent", encryption)
    assert result is None


@pytest.mark.asyncio
async def test_set_and_get_secure_setting(initialized_db):
    encryption = EncryptionManager("test-master-key", salt_provider=DbSaltProvider())

    await set_secure_setting("secret_key", "secret_value", encryption)
    result = await get_secure_setting("secret_key", encryption)

    assert result == "secret_value"

    # Verify it's stored encrypted
    raw_value = await get_setting("secret_key")
    assert raw_value != "secret_value"


@pytest.mark.asyncio
async def test_list_services_empty(initialized_db):
    services = await list_services()
    assert services == []


@pytest.mark.asyncio
async def test_list_services(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", active=True, restricted=False))
        session.add(Service(id="svc-2", name="Service 2", active=False, restricted=True))
        await session.commit()

    services = await list_services()
    assert len(services) == 2
    assert {s.id for s in services} == {"svc-1", "svc-2"}


@pytest.mark.asyncio
async def test_list_service_environments_empty(initialized_db):
    from app.repository import list_service_environments

    envs = await list_service_environments("nonexistent-service")
    assert envs == []


@pytest.mark.asyncio
async def test_list_service_environments(initialized_db):
    from app.repository import list_service_environments

    async with get_session() as session:
        session.add(
            Service(
                id="svc-1",
                name="Service 1",
                environment="dev",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-1",
                name="Service 1",
                environment="staging",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-1",
                name="Service 1",
                environment="prod",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-2",
                name="Service 2",
                environment="dev",
                active=True,
                restricted=False,
            )
        )
        await session.commit()

    envs = await list_service_environments("svc-1")
    assert set(envs) == {"dev", "staging", "prod"}

    envs2 = await list_service_environments("svc-2")
    assert envs2 == ["dev"]


@pytest.mark.asyncio
async def test_get_service_by_name(initialized_db):
    from app.repository import get_service_by_name

    async with get_session() as session:
        session.add(
            Service(
                id="svc-dev-1",
                name="My Service",
                environment="dev",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-staging-2",
                name="My Service",
                environment="staging",
                active=True,
                restricted=False,
            )
        )
        await session.commit()

    svc_dev = await get_service_by_name("My Service", "dev")
    assert svc_dev is not None
    assert svc_dev.id == "svc-dev-1"
    assert svc_dev.environment == "dev"

    svc_staging = await get_service_by_name("My Service", "staging")
    assert svc_staging is not None
    assert svc_staging.id == "svc-staging-2"

    svc_prod = await get_service_by_name("My Service", "prod")
    assert svc_prod is None

    svc_missing = await get_service_by_name("Nonexistent", "dev")
    assert svc_missing is None


@pytest.mark.asyncio
async def test_list_environments_for_service_name(initialized_db):
    from app.repository import list_environments_for_service_name

    async with get_session() as session:
        session.add(
            Service(
                id="svc-dev-1",
                name="Shared Service",
                environment="dev",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-staging-2",
                name="Shared Service",
                environment="staging",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-prod-3",
                name="Shared Service",
                environment="prod",
                active=True,
                restricted=False,
            )
        )
        session.add(
            Service(
                id="svc-other",
                name="Other Service",
                environment="dev",
                active=True,
                restricted=False,
            )
        )
        await session.commit()

    envs = await list_environments_for_service_name("Shared Service")
    assert set(envs) == {"dev", "staging", "prod"}

    envs2 = await list_environments_for_service_name("Other Service")
    assert envs2 == ["dev"]

    envs3 = await list_environments_for_service_name("Nonexistent")
    assert envs3 == []


@pytest.mark.asyncio
async def test_list_templates_all(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service", active=True, restricted=False))
        session.add(
            Template(
                id="t1",
                service_id="svc-1",
                name="T1",
                template_type="email",
                content="C1",
                version=1,
            )
        )
        session.add(
            Template(
                id="t2",
                service_id="svc-1",
                name="T2",
                template_type="sms",
                content="C2",
                version=1,
            )
        )
        await session.commit()

    templates = await list_templates()
    assert len(templates) == 2


@pytest.mark.asyncio
async def test_list_templates_by_service(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", active=True, restricted=False))
        session.add(Service(id="svc-2", name="Service 2", active=True, restricted=False))
        session.add(
            Template(
                id="t1",
                service_id="svc-1",
                name="T1",
                template_type="email",
                content="C1",
                version=1,
            )
        )
        session.add(
            Template(
                id="t2",
                service_id="svc-2",
                name="T2",
                template_type="email",
                content="C2",
                version=1,
            )
        )
        await session.commit()

    templates = await list_templates(service_id="svc-1")
    assert len(templates) == 1
    assert templates[0].id == "t1"


@pytest.mark.asyncio
async def test_list_templates_by_type(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service", active=True, restricted=False))
        session.add(
            Template(
                id="t1",
                service_id="svc-1",
                name="T1",
                template_type="email",
                content="C1",
                version=1,
            )
        )
        session.add(
            Template(
                id="t2",
                service_id="svc-1",
                name="T2",
                template_type="sms",
                content="C2",
                version=1,
            )
        )
        await session.commit()

    templates = await list_templates(template_type="email")
    assert len(templates) == 1
    assert templates[0].id == "t1"
    assert templates[0].template_type == "email"


@pytest.mark.asyncio
async def test_list_templates_by_service_and_type(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", active=True, restricted=False))
        session.add(Service(id="svc-2", name="Service 2", active=True, restricted=False))
        session.add(
            Template(
                id="t1",
                service_id="svc-1",
                name="T1",
                template_type="email",
                content="C1",
                version=1,
            )
        )
        session.add(
            Template(
                id="t2",
                service_id="svc-1",
                name="T2",
                template_type="sms",
                content="C2",
                version=1,
            )
        )
        session.add(
            Template(
                id="t3",
                service_id="svc-2",
                name="T3",
                template_type="email",
                content="C3",
                version=1,
            )
        )
        await session.commit()

    templates = await list_templates(service_id="svc-1", template_type="email")
    assert len(templates) == 1
    assert templates[0].id == "t1"


@pytest.mark.asyncio
async def test_list_local_keys_empty(initialized_db):
    keys = await list_local_keys()
    assert keys == []


@pytest.mark.asyncio
async def test_list_local_keys_all(initialized_db):
    async with get_session() as session:
        session.add(
            LocalApiKey(
                service_id="svc-1",
                environment="dev",
                key_name="Key1",
                key_secret="enc1",
                key_type="normal",
            )
        )
        session.add(
            LocalApiKey(
                service_id="svc-2",
                environment="prod",
                key_name="Key2",
                key_secret="enc2",
                key_type="test",
            )
        )
        await session.commit()

    keys = await list_local_keys()
    assert len(keys) == 2


@pytest.mark.asyncio
async def test_list_local_keys_by_service(initialized_db):
    async with get_session() as session:
        session.add(
            LocalApiKey(
                service_id="svc-1",
                environment="dev",
                key_name="Key1",
                key_secret="enc1",
                key_type="normal",
            )
        )
        session.add(
            LocalApiKey(
                service_id="svc-1",
                environment="prod",
                key_name="Key2",
                key_secret="enc2",
                key_type="test",
            )
        )
        await session.commit()

    keys = await list_local_keys(service_id="svc-1", environment="dev")
    assert len(keys) == 1
    assert keys[0].key_name == "Key1"


@pytest.mark.asyncio
async def test_add_local_key(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())

    await add_local_key(
        encryption=encryption,
        service_id="svc-1",
        environment="dev",
        key_name="Test Key",
        key_secret="my-secret-123",
        key_type="normal",
    )

    keys = await list_local_keys(service_id="svc-1", environment="dev")
    assert len(keys) == 1
    assert keys[0].key_name == "Test Key"
    assert keys[0].key_type == "normal"
    assert keys[0].key_secret != "my-secret-123"  # Should be encrypted


@pytest.mark.asyncio
async def test_resolve_local_key(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())

    await add_local_key(
        encryption=encryption,
        service_id="svc-1",
        environment="dev",
        key_name="Test Key",
        key_secret="my-secret-456",
        key_type="test",
    )

    keys = await list_local_keys()
    key_id = keys[0].id

    decrypted = await resolve_local_key(encryption, key_id)
    assert decrypted == "my-secret-456"


@pytest.mark.asyncio
async def test_list_api_keys_empty(initialized_db):
    keys = await list_api_keys()
    assert keys == []


@pytest.mark.asyncio
async def test_list_api_keys(initialized_db):
    async with get_session() as session:
        session.add(ApiKey(id="key-1", name="Key 1", expiry_date="2025-12-31", created_by="user-1"))
        session.add(ApiKey(id="key-2", name="Key 2", expiry_date=None, created_by="user-2"))
        await session.commit()

    keys = await list_api_keys()
    assert len(keys) == 2
    assert {k.id for k in keys} == {"key-1", "key-2"}


@pytest.mark.asyncio
async def test_upsert_api_keys_persists_last_used_at(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", active=True))
        await session.commit()

    await upsert_api_keys(
        [
            {
                "id": "key-1",
                "name": "Key 1",
                "key_type": "normal",
                "revoked": False,
                "last_used_at": "2026-07-20T19:12:12.858044",
            },
            {
                "id": "key-2",
                "name": "Key 2",
                "key_type": "normal",
                "revoked": False,
                "last_used_at": None,
            },
        ],
        environment="dev",
        service_id="svc-1",
    )

    keys = {k.id: k for k in await list_api_keys()}
    assert keys["key-1"].last_used_at == "2026-07-20T19:12:12.858044"
    assert keys["key-2"].last_used_at is None


@pytest.mark.asyncio
async def test_update_api_key_expiry(initialized_db):
    async with get_session() as session:
        session.add(
            ApiKey(
                id="key-1",
                service_id="svc-1",
                environment="dev",
                name="Key 1",
                expiry_date="2025-12-31",
            )
        )
        await session.commit()

    updated = await update_api_key_expiry(
        service_id="svc-1",
        key_id="key-1",
        expiry_date="2026-04-08",
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ApiKey).where(ApiKey.id == "key-1"))).scalar_one()
        assert record.expiry_date == "2026-04-08"


@pytest.mark.asyncio
async def test_mark_api_key_revoked(initialized_db):
    async with get_session() as session:
        session.add(
            ApiKey(
                id="key-1",
                service_id="svc-1",
                environment="dev",
                name="Key 1",
                revoked=False,
            )
        )
        await session.commit()

    updated = await mark_api_key_revoked(service_id="svc-1", key_id="key-1", environment="dev")
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ApiKey).where(ApiKey.id == "key-1"))).scalar_one()
        assert record.revoked is True
        assert record.expiry_date is not None
        expiry = datetime.fromisoformat(record.expiry_date)
        assert expiry.tzinfo is not None


@pytest.mark.asyncio
async def test_multiple_operations(initialized_db):
    encryption = EncryptionManager("master-key", salt_provider=DbSaltProvider())

    # Add services
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", active=True, restricted=False))
        await session.commit()

    # Add local key
    await add_local_key(encryption, "svc-1", "dev", "Key1", "secret1", "normal")

    # Add template
    async with get_session() as session:
        session.add(
            Template(
                id="tmpl-1",
                service_id="svc-1",
                name="Template 1",
                template_type="email",
                content="Hello",
                version=1,
            )
        )
        await session.commit()

    # Verify all
    services = await list_services()
    templates = await list_templates(service_id="svc-1")
    keys = await list_local_keys(service_id="svc-1", environment="dev")

    assert len(services) == 1
    assert len(templates) == 1
    assert len(keys) == 1


# --- Additional coverage tests ---


@pytest.mark.asyncio
async def test_list_services_with_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="prod"))
        await session.commit()

    services = await list_services(environment="dev")
    assert len(services) == 1
    assert services[0].id == "svc-1"


@pytest.mark.asyncio
async def test_list_services_with_multiple_environments(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="staging"))
        session.add(Service(id="svc-3", name="Svc3", active=True, environment="prod"))
        await session.commit()

    # Test filtering with multiple environments
    services = await list_services(environment=["dev", "staging"])
    assert len(services) == 2
    ids = {s.id for s in services}
    assert ids == {"svc-1", "svc-2"}

    # Test with empty list (should return all)
    services = await list_services(environment=[])
    assert len(services) == 3

    # Test with None (should return all)
    services = await list_services(environment=None)
    assert len(services) == 3


@pytest.mark.asyncio
async def test_list_templates_with_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc", active=True, environment="dev"))
        session.add(
            Template(
                id="t1",
                service_id="svc-1",
                name="T1",
                template_type="email",
                content="C",
                version=1,
                environment="dev",
            )
        )
        session.add(
            Template(
                id="t2",
                service_id="svc-1",
                name="T2",
                template_type="email",
                content="C",
                version=1,
                environment="prod",
            )
        )
        await session.commit()

    templates = await list_templates(environment="dev")
    assert len(templates) == 1
    assert templates[0].id == "t1"


@pytest.mark.asyncio
async def test_list_api_keys_with_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="prod"))
        session.add(ApiKey(id="k1", name="K1", environment="dev", service_id="svc-1"))
        session.add(ApiKey(id="k2", name="K2", environment="prod", service_id="svc-1"))
        await session.commit()

    keys = await list_api_keys(environment="dev")
    assert len(keys) == 1
    assert keys[0].id == "k1"


@pytest.mark.asyncio
async def test_update_api_key_expiry_not_found(initialized_db):
    result = await update_api_key_expiry(service_id="nonexistent", key_id="nonexistent", expiry_date="2026-01-01")
    assert result is False


@pytest.mark.asyncio
async def test_mark_api_key_revoked_not_found(initialized_db):
    result = await mark_api_key_revoked(service_id="nonexistent", key_id="nonexistent")
    assert result is False


def test_is_expired_none():
    assert _is_expired(None) is False


def test_is_expired_empty_string():
    assert _is_expired("") is False


def test_is_expired_past_date():
    assert _is_expired("2020-01-01T00:00:00+00:00") is True


def test_is_expired_future_date():
    assert _is_expired("2099-12-31T23:59:59+00:00") is False


def test_is_expired_invalid_string():
    assert _is_expired("not-a-date") is False


def test_is_expired_naive_past_date():
    """Offset-naive timestamps are treated as UTC."""
    assert _is_expired("2020-01-01T00:00:00") is True


def test_is_expired_naive_future_date():
    assert _is_expired("2099-12-31T23:59:59") is False


@pytest.mark.asyncio
async def test_mark_api_key_revoked_preserves_past_expiry(initialized_db):
    """A key that is already expired keeps its original expiry_date."""
    past_expiry = "2020-06-01T00:00:00+00:00"
    async with get_session() as session:
        session.add(
            ApiKey(
                id="key-exp",
                service_id="svc-1",
                environment="dev",
                name="Expired Key",
                revoked=False,
                expiry_date=past_expiry,
            )
        )
        await session.commit()

    updated = await mark_api_key_revoked(service_id="svc-1", key_id="key-exp", environment="dev")
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ApiKey).where(ApiKey.id == "key-exp"))).scalar_one()
        assert record.revoked is True
        assert record.expiry_date == past_expiry


@pytest.mark.asyncio
async def test_mark_api_key_revoked_updates_future_expiry(initialized_db):
    """A key with a future expiry gets its expiry_date overwritten to now."""
    future_expiry = "2099-12-31T23:59:59+00:00"
    async with get_session() as session:
        session.add(
            ApiKey(
                id="key-fut",
                service_id="svc-1",
                environment="dev",
                name="Future Key",
                revoked=False,
                expiry_date=future_expiry,
            )
        )
        await session.commit()

    updated = await mark_api_key_revoked(service_id="svc-1", key_id="key-fut", environment="dev")
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ApiKey).where(ApiKey.id == "key-fut"))).scalar_one()
        assert record.revoked is True
        assert record.expiry_date != future_expiry
        expiry = datetime.fromisoformat(record.expiry_date)
        assert expiry.tzinfo is not None


@pytest.mark.asyncio
async def test_mark_api_key_revoked_sets_expiry_when_none(initialized_db):
    """A key with no expiry_date gets one set on revocation."""
    async with get_session() as session:
        session.add(
            ApiKey(
                id="key-none",
                service_id="svc-1",
                environment="dev",
                name="No Expiry Key",
                revoked=False,
                expiry_date=None,
            )
        )
        await session.commit()

    updated = await mark_api_key_revoked(service_id="svc-1", key_id="key-none", environment="dev")
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ApiKey).where(ApiKey.id == "key-none"))).scalar_one()
        assert record.revoked is True
        assert record.expiry_date is not None
        expiry = datetime.fromisoformat(record.expiry_date)
        assert expiry.tzinfo is not None


@pytest.mark.asyncio
async def test_list_sms_senders_empty(initialized_db):
    senders = await list_sms_senders()
    assert senders == []


@pytest.mark.asyncio
async def test_list_sms_senders_with_data(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc", active=True, environment="dev"))
        session.add(
            SmsSender(
                id="s1",
                environment="dev",
                service_id="svc-1",
                sms_sender="+1555",
                is_default=True,
                archived=False,
            )
        )
        session.add(
            SmsSender(
                id="s2",
                environment="prod",
                service_id="svc-1",
                sms_sender="+1666",
                is_default=False,
                archived=False,
            )
        )
        await session.commit()

    senders = await list_sms_senders(service_id="svc-1", environment="dev")
    assert len(senders) == 1
    assert senders[0].id == "s1"


@pytest.mark.asyncio
async def test_list_provider_details_empty(initialized_db):
    providers = await list_provider_details()
    assert providers == []


@pytest.mark.asyncio
async def test_list_provider_details_with_environment(initialized_db):
    async with get_session() as session:
        session.add(
            ProviderDetail(
                id="p1",
                environment="dev",
                active=True,
                display_name="P1",
                identifier="p1",
                notification_type="email",
            )
        )
        session.add(
            ProviderDetail(
                id="p2",
                environment="prod",
                active=True,
                display_name="P2",
                identifier="p2",
                notification_type="sms",
            )
        )
        await session.commit()

    providers = await list_provider_details(environment="dev")
    assert len(providers) == 1
    assert providers[0].id == "p1"


@pytest.mark.asyncio
async def test_list_communication_items_empty(initialized_db):
    items = await list_communication_items()
    assert items == []


@pytest.mark.asyncio
async def test_list_communication_items_with_environment(initialized_db):
    async with get_session() as session:
        session.add(
            CommunicationItem(
                id="c1",
                environment="dev",
                name="Item1",
                va_profile_item_id=1,
                default_send_indicator=True,
            )
        )
        session.add(
            CommunicationItem(
                id="c2",
                environment="prod",
                name="Item2",
                va_profile_item_id=2,
                default_send_indicator=False,
            )
        )
        await session.commit()

    items = await list_communication_items(environment="dev")
    assert len(items) == 1
    assert items[0].id == "c1"


@pytest.mark.asyncio
async def test_list_users_empty(initialized_db):
    users = await list_users()
    assert users == []


@pytest.mark.asyncio
async def test_list_users_with_environment(initialized_db):
    async with get_session() as session:
        session.add(User(id="u1", environment="dev", email_address="user1@test.com", name="User1"))
        session.add(
            User(
                id="u2",
                environment="prod",
                email_address="user2@test.com",
                name="User2",
            )
        )
        session.add(
            User(
                id="u3",
                environment="dev",
                email_address="_archived@test.com",
                name="Archived",
            )
        )
        await session.commit()

    users = await list_users(environment="dev")
    assert len(users) == 1
    assert users[0].id == "u1"


@pytest.mark.asyncio
async def test_upsert_users_requires_encryption(initialized_db):
    with pytest.raises(ValueError, match="EncryptionManager is required for upsert_users"):
        await upsert_users(
            [
                {
                    "id": "u1",
                    "name": "User One",
                    "email_address": "user1@test.com",
                }
            ],
            "dev",
        )

    async with get_session() as session:
        stored = await session.get(User, ("u1", "dev"))
        assert stored is None


@pytest.mark.asyncio
async def test_upsert_users_encrypts_name_and_email(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())

    await upsert_users(
        [
            {
                "id": "u1",
                "name": "User One",
                "email_address": "user1@test.com",
                "state": "active",
            }
        ],
        "dev",
        encryption=encryption,
    )

    async with get_session() as session:
        stored = await session.get(User, ("u1", "dev"))
        assert stored is not None
        assert stored.name != "User One"
        assert stored.email_address != "user1@test.com"
        assert await encryption.decrypt(stored.name) == "User One"
        assert await encryption.decrypt(stored.email_address) == "user1@test.com"


@pytest.mark.asyncio
async def test_upsert_users_prunes_missing_users_per_environment(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
    users = [{"id": "u1", "email_address": "a@test.com"}, {"id": "u2", "email_address": "b@test.com"}]
    await upsert_users(users, "dev", encryption=encryption)
    await upsert_users(users, "staging", encryption=encryption)

    await upsert_users([users[0]], "dev", encryption=encryption)

    async with get_session() as session:
        ids = {(u.id, u.environment) for u in (await session.execute(select(User))).scalars()}
    assert ids == {("u1", "dev"), ("u1", "staging"), ("u2", "staging")}


@pytest.mark.asyncio
async def test_upsert_users_empty_list_prunes_only_that_environment(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
    await upsert_users([{"id": "u1"}], "dev", encryption=encryption)
    await upsert_users([{"id": "u1"}], "staging", encryption=encryption)

    await upsert_users([], "dev", encryption=encryption)

    async with get_session() as session:
        ids = {(u.id, u.environment) for u in (await session.execute(select(User))).scalars()}
    assert ids == {("u1", "staging")}


@pytest.mark.asyncio
async def test_list_users_decrypts_name_and_email(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
    encrypted_name = await encryption.encrypt("User One")
    encrypted_email = await encryption.encrypt("user1@test.com")

    async with get_session() as session:
        session.add(User(id="u1", environment="dev", email_address=encrypted_email, name=encrypted_name))
        await session.commit()

    users = await list_users(environment="dev", encryption=encryption)
    assert len(users) == 1
    assert users[0].name == "User One"
    assert users[0].email_address == "user1@test.com"


@pytest.mark.asyncio
async def test_list_users_raises_without_encryption_when_encrypted_data_exists(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
    encrypted_name = await encryption.encrypt("User One")
    encrypted_email = await encryption.encrypt("user1@test.com")

    async with get_session() as session:
        session.add(User(id="u1", environment="dev", email_address=encrypted_email, name=encrypted_name))
        await session.commit()

    with pytest.raises(ValueError, match="EncryptionManager is required to list users"):
        await list_users(environment="dev")


@pytest.mark.asyncio
async def test_list_users_raises_for_plaintext_with_encryption(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())

    async with get_session() as session:
        session.add(User(id="u1", environment="dev", email_address="legacy@test.com", name="Legacy User"))
        await session.commit()

    with pytest.raises(ValueError, match="Plaintext user identity data detected"):
        await list_users(environment="dev", encryption=encryption)


@pytest.mark.asyncio
async def test_list_users_filters_archived_when_email_is_encrypted(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
    encrypted_archived_email = await encryption.encrypt("_archived@test.com")
    encrypted_active_email = await encryption.encrypt("active@test.com")
    encrypted_archived_name = await encryption.encrypt("Archived")
    encrypted_active_name = await encryption.encrypt("Active")

    async with get_session() as session:
        session.add(
            User(
                id="u1",
                environment="dev",
                email_address=encrypted_archived_email,
                name=encrypted_archived_name,
            )
        )
        session.add(User(id="u2", environment="dev", email_address=encrypted_active_email, name=encrypted_active_name))
        await session.commit()

    users = await list_users(environment="dev", encryption=encryption)
    assert [user.id for user in users] == ["u2"]
    assert users[0].email_address == "active@test.com"


@pytest.mark.asyncio
async def test_migrate_plaintext_users_to_encrypted_is_idempotent(initialized_db):
    encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())

    async with get_session() as session:
        session.add(User(id="u1", environment="dev", email_address="user1@test.com", name="User One"))
        await session.commit()

    first_count = await migrate_plaintext_users_to_encrypted(encryption=encryption, environment="dev")
    second_count = await migrate_plaintext_users_to_encrypted(encryption=encryption, environment="dev")

    assert first_count == 1
    assert second_count == 0

    async with get_session() as session:
        stored = await session.get(User, ("u1", "dev"))
        assert stored is not None
        assert stored.name != "User One"
        assert stored.email_address != "user1@test.com"

    users = await list_users(environment="dev", encryption=encryption)
    assert users[0].name == "User One"
    assert users[0].email_address == "user1@test.com"


@pytest.mark.asyncio
async def test_list_api_keys_by_service_id(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True))
        session.add(Service(id="svc-2", name="Svc2", active=True))
        session.add(ApiKey(id="key-1", service_id="svc-1", name="Key 1"))
        session.add(ApiKey(id="key-2", service_id="svc-2", name="Key 2"))
        await session.commit()

    keys = await list_api_keys(service_id="svc-1")
    assert len(keys) == 1
    assert keys[0].id == "key-1"


@pytest.mark.asyncio
async def test_list_inbound_numbers_by_service_id(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222", service_id="svc-2"))
        await session.commit()

    numbers = await list_inbound_numbers(service_id="svc-1")
    assert len(numbers) == 1
    assert numbers[0].id == "n1"


@pytest.mark.asyncio
async def test_list_inbound_numbers_by_environment(initialized_db):
    async with get_session() as session:
        session.add(InboundNumber(id="n1", environment="dev", number="+1111"))
        session.add(InboundNumber(id="n2", environment="staging", number="+2222"))
        await session.commit()

    numbers = await list_inbound_numbers(environment="dev")
    assert len(numbers) == 1
    assert numbers[0].id == "n1"


@pytest.mark.asyncio
async def test_list_inbound_numbers_unassigned_only(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222"))
        await session.commit()

    numbers = await list_inbound_numbers(service_id=UNASSIGNED_SERVICE_FILTER)
    assert [n.id for n in numbers] == ["n2"]


@pytest.mark.asyncio
async def test_list_inbound_numbers_unassigned_plus_service(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222", service_id="svc-2"))
        session.add(InboundNumber(id="n3", environment="dev", number="+3333"))
        await session.commit()

    numbers = await list_inbound_numbers(service_id=["svc-1", UNASSIGNED_SERVICE_FILTER])
    assert sorted(n.id for n in numbers) == ["n1", "n3"]


@pytest.mark.asyncio
async def test_list_inbound_numbers_no_service_filter_returns_all(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222"))
        await session.commit()

    numbers = await list_inbound_numbers()
    assert sorted(n.id for n in numbers) == ["n1", "n2"]


@pytest.mark.asyncio
async def test_list_inbound_numbers_empty_string_service_id_returns_all(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222"))
        await session.commit()

    numbers = await list_inbound_numbers(service_id="")
    assert sorted(n.id for n in numbers) == ["n1", "n2"]


@pytest.mark.asyncio
async def test_list_inbound_numbers_empty_string_is_ignored_alongside_the_sentinel(initialized_db):
    # Characterization guard, not a driver: this passes with or without the `sid and`
    # filter in _service_filter_with_unassigned, because n3 is dropped by the
    # archived-service clause either way ("" is neither NULL nor an active service id).
    # n3 exists so the guard is what excludes it once that clause is loosened -- without
    # the guard the filter degrades to `IN ('') OR IS NULL`, which would then match n3.
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222"))
        session.add(InboundNumber(id="n3", environment="dev", number="+3333", service_id=""))
        await session.commit()

    numbers = await list_inbound_numbers(service_id=["", UNASSIGNED_SERVICE_FILTER])
    assert [n.id for n in numbers] == ["n2"]


@pytest.mark.asyncio
async def test_list_inbound_numbers_unassigned_is_environment_scoped(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222"))
        session.add(InboundNumber(id="n3", environment="staging", number="+3333"))
        await session.commit()

    numbers = await list_inbound_numbers(service_id=UNASSIGNED_SERVICE_FILTER, environment="dev")
    assert [n.id for n in numbers] == ["n2"]


@pytest.mark.asyncio
async def test_update_inbound_number(initialized_db):
    async with get_session() as session:
        session.add(
            InboundNumber(
                id="n1",
                environment="dev",
                number="+15551234567",
                provider="pinpoint",
                active=True,
                self_managed=False,
            )
        )
        await session.commit()

    updated = await update_inbound_number(
        inbound_number_id="n1",
        number="+15559876543",
        active=False,
        url_endpoint="https://example.com/callback",
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(InboundNumber).where(InboundNumber.id == "n1"))).scalar_one()
        assert record.number == "+15559876543"
        assert record.active is False
        assert record.url_endpoint == "https://example.com/callback"


@pytest.mark.asyncio
async def test_update_inbound_number_sets_service(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-9", name="Nine", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+15551234567"))
        await session.commit()

    updated = await update_inbound_number(
        inbound_number_id="n1",
        service_id="svc-9",
        environment="dev",
    )
    assert updated is True

    numbers = await list_inbound_numbers(environment="dev")
    assert numbers[0].service_id == "svc-9"


@pytest.mark.asyncio
async def test_update_inbound_number_none_service_id_leaves_service_intact(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-9", name="Nine", active=True, environment="dev"))
        session.add(
            InboundNumber(
                id="n1",
                environment="dev",
                number="+15551234567",
                service_id="svc-9",
            )
        )
        await session.commit()

    updated = await update_inbound_number(
        inbound_number_id="n1",
        number="+15559999999",
        environment="dev",
    )
    assert updated is True

    numbers = await list_inbound_numbers(environment="dev")
    assert numbers[0].service_id == "svc-9"
    assert numbers[0].number == "+15559999999"


@pytest.mark.asyncio
async def test_update_inbound_number_accepts_an_uncached_service_id(initialized_db):
    async with get_session() as session:
        session.add(InboundNumber(id="n1", environment="dev", number="+15551234567"))
        await session.commit()

    updated = await update_inbound_number(
        inbound_number_id="n1",
        service_id="svc-not-cached",
        environment="dev",
    )
    assert updated is True

    # NOTE: list_inbound_numbers() filters out rows whose service_id is not a cached,
    # non-archived Service, so it cannot observe this row.  Read it directly.
    async with get_session() as session:
        record = (await session.execute(select(InboundNumber).where(InboundNumber.id == "n1"))).scalar_one()
        assert record.service_id == "svc-not-cached"


@pytest.mark.asyncio
async def test_update_inbound_number_not_found(initialized_db):
    result = await update_inbound_number(
        inbound_number_id="nonexistent",
        number="+15551111111",
        environment="dev",
    )
    assert result is False


@pytest.mark.asyncio
async def test_update_inbound_number_partial_update(initialized_db):
    async with get_session() as session:
        session.add(
            InboundNumber(
                id="n2",
                environment="dev",
                number="+15551234567",
                provider="pinpoint",
                active=True,
                self_managed=False,
            )
        )
        await session.commit()

    # Only update active
    updated = await update_inbound_number(
        inbound_number_id="n2",
        active=False,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(InboundNumber).where(InboundNumber.id == "n2"))).scalar_one()
        assert record.active is False
        assert record.number == "+15551234567"  # Unchanged
        assert record.provider == "pinpoint"  # Unchanged


@pytest.mark.asyncio
async def test_update_service(initialized_db):
    async with get_session() as session:
        session.add(
            Service(
                id="svc-1",
                environment="dev",
                name="Test Service",
                active=True,
                restricted=False,
                message_limit=1000,
                rate_limit=50,
                research_mode=False,
                count_as_live=True,
                prefix_sms=False,
            )
        )
        await session.commit()

    updated = await update_service(
        service_id="svc-1",
        message_limit=5000,
        rate_limit=100,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(Service).where(Service.id == "svc-1"))).scalar_one()
        assert record.message_limit == 5000
        assert record.rate_limit == 100
        assert record.name == "Test Service"  # Unchanged
        assert record.active is True  # Unchanged


@pytest.mark.asyncio
async def test_update_service_not_found(initialized_db):
    result = await update_service(
        service_id="nonexistent",
        message_limit=5000,
        environment="dev",
    )
    assert result is False


@pytest.mark.asyncio
async def test_update_service_partial_message_limit(initialized_db):
    async with get_session() as session:
        session.add(
            Service(
                id="svc-2",
                environment="dev",
                name="Partial Test",
                active=True,
                restricted=False,
                message_limit=1000,
                rate_limit=50,
                research_mode=False,
                count_as_live=True,
                prefix_sms=False,
            )
        )
        await session.commit()

    updated = await update_service(
        service_id="svc-2",
        message_limit=3000,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(Service).where(Service.id == "svc-2"))).scalar_one()
        assert record.message_limit == 3000
        assert record.rate_limit == 50  # Unchanged


@pytest.mark.asyncio
async def test_update_service_partial_rate_limit(initialized_db):
    async with get_session() as session:
        session.add(
            Service(
                id="svc-3",
                environment="dev",
                name="Rate Test",
                active=True,
                restricted=False,
                message_limit=1000,
                rate_limit=50,
                research_mode=False,
                count_as_live=True,
                prefix_sms=False,
            )
        )
        await session.commit()

    updated = await update_service(
        service_id="svc-3",
        rate_limit=200,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(Service).where(Service.id == "svc-3"))).scalar_one()
        assert record.message_limit == 1000  # Unchanged
        assert record.rate_limit == 200


@pytest.mark.asyncio
async def test_update_provider_detail(initialized_db):
    async with get_session() as session:
        session.add(
            ProviderDetail(
                id="prov-1",
                environment="dev",
                active=False,
                priority=5,
                load_balancing_weight=10,
            )
        )
        await session.commit()

    updated = await update_provider_detail(
        provider_id="prov-1",
        priority=10,
        active=True,
        load_balancing_weight=50,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ProviderDetail).where(ProviderDetail.id == "prov-1"))).scalar_one()
        assert record.priority == 10
        assert record.active is True
        assert record.load_balancing_weight == 50


@pytest.mark.asyncio
async def test_update_provider_detail_not_found(initialized_db):
    result = await update_provider_detail(
        provider_id="nonexistent",
        priority=10,
        environment="dev",
    )
    assert result is False


@pytest.mark.asyncio
async def test_update_provider_detail_partial_update(initialized_db):
    async with get_session() as session:
        session.add(
            ProviderDetail(
                id="prov-2",
                environment="dev",
                active=True,
                priority=5,
                load_balancing_weight=100,
            )
        )
        await session.commit()

    # Only update priority
    updated = await update_provider_detail(
        provider_id="prov-2",
        priority=15,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(ProviderDetail).where(ProviderDetail.id == "prov-2"))).scalar_one()
        assert record.priority == 15
        assert record.active is True  # Unchanged
        assert record.load_balancing_weight == 100  # Unchanged


@pytest.mark.asyncio
async def test_update_sms_sender(initialized_db):
    async with get_session() as session:
        session.add(
            SmsSender(
                id="sms-1",
                environment="dev",
                service_id="svc-1",
                sms_sender="+15551234567",
                is_default=False,
                description="Original",
                rate_limit=100,
            )
        )
        await session.commit()

    updated = await update_sms_sender(
        sms_sender_id="sms-1",
        sms_sender="+15559876543",
        description="Updated",
        is_default=True,
        rate_limit=200,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(SmsSender).where(SmsSender.id == "sms-1"))).scalar_one()
        assert record.sms_sender == "+15559876543"
        assert record.description == "Updated"
        assert record.is_default is True
        assert record.rate_limit == 200


@pytest.mark.asyncio
async def test_update_sms_sender_not_found(initialized_db):
    result = await update_sms_sender(
        sms_sender_id="nonexistent",
        sms_sender="+15551111111",
        environment="dev",
    )
    assert result is False


@pytest.mark.asyncio
async def test_update_sms_sender_partial_update(initialized_db):
    async with get_session() as session:
        session.add(
            SmsSender(
                id="sms-2",
                environment="dev",
                service_id="svc-1",
                sms_sender="+15551234567",
                is_default=False,
                description="Original description",
                rate_limit=100,
            )
        )
        await session.commit()

    # Only update is_default
    updated = await update_sms_sender(
        sms_sender_id="sms-2",
        is_default=True,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(SmsSender).where(SmsSender.id == "sms-2"))).scalar_one()
        assert record.is_default is True
        assert record.sms_sender == "+15551234567"  # Unchanged
        assert record.description == "Original description"  # Unchanged
        assert record.rate_limit == 100  # Unchanged


@pytest.mark.asyncio
async def test_update_sms_sender_with_specifics(initialized_db):
    async with get_session() as session:
        session.add(
            SmsSender(
                id="sms-3",
                environment="dev",
                service_id="svc-1",
                sms_sender="+15551234567",
                is_default=False,
                description="Original",
            )
        )
        await session.commit()

    sender_specifics = {"messaging_service_sid": "MG0000000000000000000000"}
    updated = await update_sms_sender(
        sms_sender_id="sms-3",
        sms_sender_specifics=sender_specifics,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(SmsSender).where(SmsSender.id == "sms-3"))).scalar_one()
        assert record.sms_sender_specifics == sender_specifics


@pytest.mark.asyncio
async def test_update_communication_item(initialized_db):
    async with get_session() as session:
        session.add(
            CommunicationItem(
                id="comm-1",
                environment="dev",
                name="Test Item",
                va_profile_item_id=5,
                default_send_indicator=False,
            )
        )
        await session.commit()

    updated = await update_communication_item(
        item_id="comm-1",
        name="Updated Item",
        default_send_indicator=True,
        va_profile_item_id=10,
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(CommunicationItem).where(CommunicationItem.id == "comm-1"))).scalar_one()
        assert record.name == "Updated Item"
        assert record.default_send_indicator is True
        assert record.va_profile_item_id == 10


@pytest.mark.asyncio
async def test_update_communication_item_not_found(initialized_db):
    result = await update_communication_item(
        item_id="nonexistent",
        name="Test",
        environment="dev",
    )
    assert result is False


@pytest.mark.asyncio
async def test_update_template_communication_item_sets_clears_and_bumps_version(initialized_db):
    async with get_session() as session:
        session.add(
            Template(
                id="t1", service_id="s", environment="dev", name="T", template_type="email", content="c", version=3
            )
        )
        await session.commit()

    assert await update_template_communication_item("t1", "dev", "ci-1", version=4) is True
    async with get_session() as session:
        row = await session.get(Template, "t1")
        assert (row.communication_item_id, row.version) == ("ci-1", 4)

    assert await update_template_communication_item("t1", "dev", None) is True
    async with get_session() as session:
        row = await session.get(Template, "t1")
        assert (row.communication_item_id, row.version) == (None, 4)


@pytest.mark.asyncio
async def test_update_template_communication_item_missing_or_other_env(initialized_db):
    async with get_session() as session:
        session.add(Template(id="t1", service_id="s", environment="dev", name="T", template_type="email", content="c"))
        await session.commit()
    assert await update_template_communication_item("nope", "dev", "ci-1") is False
    assert await update_template_communication_item("t1", "staging", "ci-1") is False


@pytest.mark.asyncio
async def test_update_communication_item_partial_update(initialized_db):
    async with get_session() as session:
        session.add(
            CommunicationItem(
                id="comm-2",
                environment="dev",
                name="Original Name",
                va_profile_item_id=20,
                default_send_indicator=True,
            )
        )
        await session.commit()

    # Only update name
    updated = await update_communication_item(
        item_id="comm-2",
        name="New Name",
        environment="dev",
    )
    assert updated is True

    async with get_session() as session:
        record = (await session.execute(select(CommunicationItem).where(CommunicationItem.id == "comm-2"))).scalar_one()
        assert record.name == "New Name"
        assert record.va_profile_item_id == 20  # Unchanged
        assert record.default_send_indicator is True  # Unchanged


@pytest.mark.asyncio
async def test_clear_table_data_all_environments(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", environment="dev"))
        session.add(Service(id="svc-2", name="Service 2", environment="staging"))
        session.add(Service(id="svc-3", name="Service 3", environment="dev"))
        await session.commit()

    # Clear all services
    deleted = await clear_table_data("services")
    assert deleted == 3

    services = await list_services()
    assert len(services) == 0


@pytest.mark.asyncio
async def test_clear_table_data_by_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Service 1", environment="dev"))
        session.add(Service(id="svc-2", name="Service 2", environment="staging"))
        session.add(Service(id="svc-3", name="Service 3", environment="dev"))
        await session.commit()

    # Clear only dev services
    deleted = await clear_table_data("services", "dev")
    assert deleted == 2

    services = await list_services()
    assert len(services) == 1
    assert services[0].environment == "staging"


@pytest.mark.asyncio
async def test_clear_table_data_unknown_table(initialized_db):
    with pytest.raises(ValueError) as exc_info:
        await clear_table_data("nonexistent_table")
    assert "Unknown table" in str(exc_info.value)


@pytest.mark.asyncio
async def test_clear_table_data_users(initialized_db):
    async with get_session() as session:
        session.add(User(id="u1", environment="dev", name="User 1"))
        session.add(User(id="u2", environment="prod", name="User 2"))
        await session.commit()

    deleted = await clear_table_data("users", "dev")
    assert deleted == 1

    users = await list_users()
    assert len(users) == 1
    assert users[0].id == "u2"


@pytest.mark.asyncio
async def test_clear_table_data_local_api_keys(initialized_db):
    enc = EncryptionManager("test-key", salt_provider=DbSaltProvider())

    await add_local_key(enc, "svc-1", "dev", "Key1", "secret1", "normal")
    await add_local_key(enc, "svc-1", "staging", "Key2", "secret2", "normal")

    deleted = await clear_table_data("local_api_keys", "dev")
    assert deleted == 1

    keys = await list_local_keys()
    assert len(keys) == 1
    assert keys[0].environment == "staging"


# Multi-select service filtering tests


@pytest.mark.asyncio
async def test_list_templates_by_multiple_services(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", environment="dev", name="Service 1"))
        session.add(Service(id="svc-2", environment="dev", name="Service 2"))
        session.add(Service(id="svc-3", environment="dev", name="Service 3"))
        session.add(
            Template(
                id="t1",
                environment="dev",
                name="T1",
                service_id="svc-1",
                template_type="email",
                content="Hello",
            )
        )
        session.add(
            Template(
                id="t2",
                environment="dev",
                name="T2",
                service_id="svc-2",
                template_type="sms",
                content="Hi",
            )
        )
        session.add(
            Template(
                id="t3",
                environment="dev",
                name="T3",
                service_id="svc-3",
                template_type="email",
                content="Hey",
            )
        )
        await session.commit()

    templates = await list_templates(service_id=["svc-1", "svc-2"])
    assert len(templates) == 2
    assert {t.id for t in templates} == {"t1", "t2"}


@pytest.mark.asyncio
async def test_list_api_keys_by_multiple_services(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True))
        session.add(Service(id="svc-2", name="Svc2", active=True))
        session.add(Service(id="svc-3", name="Svc3", active=True))
        session.add(ApiKey(id="key-1", service_id="svc-1", name="Key 1"))
        session.add(ApiKey(id="key-2", service_id="svc-2", name="Key 2"))
        session.add(ApiKey(id="key-3", service_id="svc-3", name="Key 3"))
        await session.commit()

    keys = await list_api_keys(service_id=["svc-1", "svc-3"])
    assert len(keys) == 2
    assert {k.id for k in keys} == {"key-1", "key-3"}


@pytest.mark.asyncio
async def test_list_sms_senders_by_multiple_services(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(Service(id="svc-3", name="Svc3", active=True, environment="dev"))
        session.add(SmsSender(id="s1", environment="dev", service_id="svc-1", sms_sender="+111"))
        session.add(SmsSender(id="s2", environment="dev", service_id="svc-2", sms_sender="+222"))
        session.add(SmsSender(id="s3", environment="dev", service_id="svc-3", sms_sender="+333"))
        await session.commit()

    senders = await list_sms_senders(service_id=["svc-2", "svc-3"])
    assert len(senders) == 2
    assert {s.id for s in senders} == {"s2", "s3"}


@pytest.mark.asyncio
async def test_list_inbound_numbers_by_multiple_services(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(Service(id="svc-3", name="Svc3", active=True, environment="dev"))
        session.add(InboundNumber(id="n1", environment="dev", number="+1111", service_id="svc-1"))
        session.add(InboundNumber(id="n2", environment="dev", number="+2222", service_id="svc-2"))
        session.add(InboundNumber(id="n3", environment="dev", number="+3333", service_id="svc-3"))
        await session.commit()

    numbers = await list_inbound_numbers(service_id=["svc-1", "svc-2"])
    assert len(numbers) == 2
    assert {n.id for n in numbers} == {"n1", "n2"}


@pytest.mark.asyncio
async def test_list_templates_empty_list_returns_all(initialized_db):
    """Empty list should return all templates (no filter)."""
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(
            Template(
                id="t1",
                environment="dev",
                name="T1",
                service_id="svc-1",
                template_type="email",
                content="Hello",
            )
        )
        session.add(
            Template(
                id="t2",
                environment="dev",
                name="T2",
                service_id="svc-2",
                template_type="sms",
                content="Hi",
            )
        )
        await session.commit()

    # Empty list should behave like None
    templates = await list_templates(service_id=[])
    assert len(templates) == 2


@pytest.mark.asyncio
async def test_list_api_keys_single_service_as_list(initialized_db):
    """Single service ID as list should work the same as string."""
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True))
        session.add(Service(id="svc-2", name="Svc2", active=True))
        session.add(ApiKey(id="key-1", service_id="svc-1", name="Key 1"))
        session.add(ApiKey(id="key-2", service_id="svc-2", name="Key 2"))
        await session.commit()

    keys = await list_api_keys(service_id=["svc-1"])
    assert len(keys) == 1
    assert keys[0].id == "key-1"


@pytest.mark.asyncio
async def test_count_active_api_keys_empty(initialized_db):
    """No API keys should return empty dict."""
    counts = await count_active_api_keys_by_service()
    assert counts == {}


@pytest.mark.asyncio
async def test_count_active_api_keys_mixed(initialized_db):
    """Test correct counts with active, revoked, and expired keys."""
    async with get_session() as session:
        session.add(Service(id="svc-1", environment="dev", name="Service 1"))
        session.add(Service(id="svc-2", environment="dev", name="Service 2"))
        # svc-1: 2 active keys (1 no expiry, 1 future expiry)
        session.add(
            ApiKey(
                id="k1", service_id="svc-1", environment="dev", name="Active no expiry", revoked=False, expiry_date=None
            )
        )
        session.add(
            ApiKey(
                id="k2",
                service_id="svc-1",
                environment="dev",
                name="Active future",
                revoked=False,
                expiry_date="2099-12-31T00:00:00+00:00",
            )
        )
        # svc-1: 1 revoked key (should not count)
        session.add(
            ApiKey(id="k3", service_id="svc-1", environment="dev", name="Revoked", revoked=True, expiry_date=None)
        )
        # svc-1: 1 expired key (should not count)
        session.add(
            ApiKey(
                id="k4",
                service_id="svc-1",
                environment="dev",
                name="Expired",
                revoked=False,
                expiry_date="2020-01-01T00:00:00+00:00",
            )
        )
        # svc-2: 1 active key
        session.add(
            ApiKey(id="k5", service_id="svc-2", environment="dev", name="Active", revoked=False, expiry_date=None)
        )
        await session.commit()

    counts = await count_active_api_keys_by_service()
    assert counts[("svc-1", "dev")] == 2
    assert counts[("svc-2", "dev")] == 1


@pytest.mark.asyncio
async def test_count_active_api_keys_environment_filter(initialized_db):
    """Test filtering by environment."""
    async with get_session() as session:
        session.add(
            ApiKey(id="k1", service_id="svc-1", environment="dev", name="Dev key", revoked=False, expiry_date=None)
        )
        session.add(
            ApiKey(
                id="k2", service_id="svc-1", environment="staging", name="Staging key", revoked=False, expiry_date=None
            )
        )
        await session.commit()

    counts = await count_active_api_keys_by_service(environment="dev")
    assert counts == {("svc-1", "dev"): 1}


@pytest.mark.asyncio
async def test_count_active_api_keys_null_expiry_is_active(initialized_db):
    """Keys with NULL expiry_date should count as active."""
    async with get_session() as session:
        session.add(
            ApiKey(id="k1", service_id="svc-1", environment="dev", name="No expiry", revoked=False, expiry_date=None)
        )
        await session.commit()

    counts = await count_active_api_keys_by_service()
    assert counts[("svc-1", "dev")] == 1


@pytest.mark.asyncio
async def test_count_active_api_keys_all_revoked(initialized_db):
    """Service with only revoked keys should not appear in counts."""
    async with get_session() as session:
        session.add(
            ApiKey(id="k1", service_id="svc-1", environment="dev", name="Revoked", revoked=True, expiry_date=None)
        )
        await session.commit()

    counts = await count_active_api_keys_by_service()
    assert ("svc-1", "dev") not in counts


@pytest.mark.asyncio
async def test_count_active_api_keys_multiple_environments(initialized_db):
    """Test filtering by multiple environments."""
    async with get_session() as session:
        session.add(ApiKey(id="k1", service_id="svc-1", environment="dev", name="Dev", revoked=False))
        session.add(ApiKey(id="k2", service_id="svc-1", environment="staging", name="Staging", revoked=False))
        session.add(ApiKey(id="k3", service_id="svc-1", environment="prod", name="Prod", revoked=False))
        await session.commit()

    counts = await count_active_api_keys_by_service(environment=["dev", "staging"])
    assert ("svc-1", "dev") in counts
    assert ("svc-1", "staging") in counts
    assert ("svc-1", "prod") not in counts


@pytest.mark.asyncio
async def test_count_templates_by_service_empty(initialized_db):
    """No templates should return empty dict."""
    counts = await count_templates_by_service()
    assert counts == {}


@pytest.mark.asyncio
async def test_count_templates_by_service_counts(initialized_db):
    """Test correct template counts per service."""
    async with get_session() as session:
        session.add(Service(id="svc-1", environment="dev", name="Service 1"))
        session.add(Service(id="svc-2", environment="dev", name="Service 2"))
        session.add(
            Template(id="t1", service_id="svc-1", environment="dev", name="T1", template_type="email", content="c")
        )
        session.add(
            Template(id="t2", service_id="svc-1", environment="dev", name="T2", template_type="sms", content="c")
        )
        session.add(
            Template(id="t3", service_id="svc-2", environment="dev", name="T3", template_type="email", content="c")
        )
        await session.commit()

    counts = await count_templates_by_service()
    assert counts[("svc-1", "dev")] == 2
    assert counts[("svc-2", "dev")] == 1


@pytest.mark.asyncio
async def test_count_templates_by_service_environment_filter(initialized_db):
    """Test filtering by environment."""
    async with get_session() as session:
        session.add(
            Template(id="t1", service_id="svc-1", environment="dev", name="T1", template_type="email", content="c")
        )
        session.add(
            Template(id="t2", service_id="svc-1", environment="staging", name="T2", template_type="sms", content="c")
        )
        await session.commit()

    counts = await count_templates_by_service(environment="dev")
    assert counts == {("svc-1", "dev"): 1}


@pytest.mark.asyncio
async def test_count_templates_by_service_multiple_environments(initialized_db):
    """Test filtering by multiple environments."""
    async with get_session() as session:
        session.add(
            Template(id="t1", service_id="svc-1", environment="dev", name="T1", template_type="email", content="c")
        )
        session.add(
            Template(id="t2", service_id="svc-1", environment="staging", name="T2", template_type="sms", content="c")
        )
        session.add(
            Template(id="t3", service_id="svc-1", environment="prod", name="T3", template_type="email", content="c")
        )
        await session.commit()

    counts = await count_templates_by_service(environment=["dev", "staging"])
    assert ("svc-1", "dev") in counts
    assert ("svc-1", "staging") in counts
    assert ("svc-1", "prod") not in counts


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_empty(initialized_db):
    """No SMS senders should return empty dict."""
    counts = await count_sms_senders_by_service()
    assert counts == {}


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_counts(initialized_db):
    """Senders are counted per (service_id, environment)."""
    async with get_session() as session:
        session.add(SmsSender(id="s1", service_id="svc-1", environment="dev", sms_sender="111"))
        session.add(SmsSender(id="s2", service_id="svc-1", environment="dev", sms_sender="222"))
        session.add(SmsSender(id="s3", service_id="svc-2", environment="dev", sms_sender="333"))
        session.add(SmsSender(id="s4", service_id="svc-1", environment="staging", sms_sender="444"))
        await session.commit()

    counts = await count_sms_senders_by_service()
    assert counts == {("svc-1", "dev"): 2, ("svc-2", "dev"): 1, ("svc-1", "staging"): 1}


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_excludes_archived(initialized_db):
    """archived=True senders are not counted; a service with only archived senders is absent."""
    async with get_session() as session:
        session.add(SmsSender(id="s1", service_id="svc-1", environment="dev", sms_sender="111", archived=False))
        session.add(SmsSender(id="s2", service_id="svc-1", environment="dev", sms_sender="222", archived=True))
        session.add(SmsSender(id="s3", service_id="svc-2", environment="dev", sms_sender="333", archived=True))
        await session.commit()

    counts = await count_sms_senders_by_service()
    assert counts == {("svc-1", "dev"): 1}


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_environment_filter(initialized_db):
    """A single environment string filters results."""
    async with get_session() as session:
        session.add(SmsSender(id="s1", service_id="svc-1", environment="dev", sms_sender="111"))
        session.add(SmsSender(id="s2", service_id="svc-1", environment="staging", sms_sender="222"))
        await session.commit()

    counts = await count_sms_senders_by_service(environment="dev")
    assert counts == {("svc-1", "dev"): 1}


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_multiple_environments(initialized_db):
    """A list of environments filters results."""
    async with get_session() as session:
        session.add(SmsSender(id="s1", service_id="svc-1", environment="dev", sms_sender="111"))
        session.add(SmsSender(id="s2", service_id="svc-1", environment="staging", sms_sender="222"))
        session.add(SmsSender(id="s3", service_id="svc-1", environment="prod", sms_sender="333"))
        await session.commit()

    counts = await count_sms_senders_by_service(environment=["dev", "staging"])
    assert counts == {("svc-1", "dev"): 1, ("svc-1", "staging"): 1}


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_drops_null_environment(initialized_db):
    """Rows with environment=None cannot match a service row and are dropped."""
    async with get_session() as session:
        session.add(SmsSender(id="s1", service_id="svc-1", environment=None, sms_sender="111"))
        session.add(SmsSender(id="s2", service_id="svc-1", environment="dev", sms_sender="222"))
        await session.commit()

    counts = await count_sms_senders_by_service()
    assert counts == {("svc-1", "dev"): 1}


@pytest.mark.asyncio
async def test_count_sms_senders_by_service_ignores_archive_name_prefix(initialized_db):
    """Only the archived flag excludes a sender; the _archive name prefix used by list_sms_senders does not."""
    async with get_session() as session:
        session.add(
            SmsSender(id="s1", service_id="svc-1", environment="dev", sms_sender="_archive_111", archived=False)
        )
        await session.commit()

    counts = await count_sms_senders_by_service()
    assert counts == {("svc-1", "dev"): 1}


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_marks_missing(initialized_db):
    """Keys not in the remote set are marked revoked with expiry_date set."""
    async with get_session() as session:
        session.add(ApiKey(id="k1", service_id="svc-1", environment="dev", name="Key1", revoked=False))
        session.add(ApiKey(id="k2", service_id="svc-1", environment="dev", name="Key2", revoked=False))
        session.add(ApiKey(id="k3", service_id="svc-1", environment="dev", name="Key3", revoked=False))
        await session.commit()

    count = await mark_stale_api_keys_revoked(["k1"], "dev", "svc-1")
    assert count == 2

    async with get_session() as session:
        k1 = (await session.execute(select(ApiKey).where(ApiKey.id == "k1"))).scalar_one()
        assert k1.revoked is False
        assert k1.expiry_date is None

        for kid in ("k2", "k3"):
            row = (await session.execute(select(ApiKey).where(ApiKey.id == kid))).scalar_one()
            assert row.revoked is True
            assert row.expiry_date is not None
            expiry = datetime.fromisoformat(row.expiry_date)
            assert expiry.tzinfo is not None


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_skips_already_revoked(initialized_db):
    """Already-revoked keys are left unchanged."""
    original_expiry = "2024-06-01T00:00:00+00:00"
    async with get_session() as session:
        session.add(
            ApiKey(
                id="k1",
                service_id="svc-1",
                environment="dev",
                name="Key1",
                revoked=True,
                expiry_date=original_expiry,
            )
        )
        await session.commit()

    count = await mark_stale_api_keys_revoked([], "dev", "svc-1")
    assert count == 0

    async with get_session() as session:
        row = (await session.execute(select(ApiKey).where(ApiKey.id == "k1"))).scalar_one()
        assert row.revoked is True
        assert row.expiry_date == original_expiry


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_empty_remote_list(initialized_db):
    """An empty remote list marks all non-revoked keys as revoked."""
    async with get_session() as session:
        session.add(ApiKey(id="k1", service_id="svc-1", environment="dev", name="Key1", revoked=False))
        session.add(ApiKey(id="k2", service_id="svc-1", environment="dev", name="Key2", revoked=False))
        await session.commit()

    count = await mark_stale_api_keys_revoked([], "dev", "svc-1")
    assert count == 2


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_no_local_keys(initialized_db):
    """Returns 0 when there are no local keys for the service."""
    count = await mark_stale_api_keys_revoked(["k1"], "dev", "svc-1")
    assert count == 0


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_environment_filter(initialized_db):
    """Only keys in the target environment are affected."""
    async with get_session() as session:
        session.add(ApiKey(id="k1", service_id="svc-1", environment="dev", name="Dev Key", revoked=False))
        session.add(ApiKey(id="k2", service_id="svc-1", environment="staging", name="Staging Key", revoked=False))
        await session.commit()

    count = await mark_stale_api_keys_revoked([], "dev", "svc-1")
    assert count == 1

    async with get_session() as session:
        dev_key = (await session.execute(select(ApiKey).where(ApiKey.id == "k1"))).scalar_one()
        assert dev_key.revoked is True

        staging_key = (await session.execute(select(ApiKey).where(ApiKey.id == "k2"))).scalar_one()
        assert staging_key.revoked is False


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_service_filter(initialized_db):
    """Only keys for the target service are affected."""
    async with get_session() as session:
        session.add(ApiKey(id="k1", service_id="svc-1", environment="dev", name="Svc1 Key", revoked=False))
        session.add(ApiKey(id="k2", service_id="svc-2", environment="dev", name="Svc2 Key", revoked=False))
        await session.commit()

    count = await mark_stale_api_keys_revoked([], "dev", "svc-1")
    assert count == 1

    async with get_session() as session:
        svc1_key = (await session.execute(select(ApiKey).where(ApiKey.id == "k1"))).scalar_one()
        assert svc1_key.revoked is True

        svc2_key = (await session.execute(select(ApiKey).where(ApiKey.id == "k2"))).scalar_one()
        assert svc2_key.revoked is False


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_preserves_past_expiry(initialized_db):
    """Stale key with a past expiry_date keeps its original value."""
    past_expiry = "2020-01-01T00:00:00+00:00"
    async with get_session() as session:
        session.add(
            ApiKey(
                id="k1",
                service_id="svc-1",
                environment="dev",
                name="Expired Key",
                revoked=False,
                expiry_date=past_expiry,
            )
        )
        await session.commit()

    count = await mark_stale_api_keys_revoked([], "dev", "svc-1")
    assert count == 1

    async with get_session() as session:
        row = (await session.execute(select(ApiKey).where(ApiKey.id == "k1"))).scalar_one()
        assert row.revoked is True
        assert row.expiry_date == past_expiry


@pytest.mark.asyncio
async def test_mark_stale_api_keys_revoked_updates_future_expiry(initialized_db):
    """Stale key with a future expiry_date gets it overwritten to now."""
    future_expiry = "2099-12-31T23:59:59+00:00"
    async with get_session() as session:
        session.add(
            ApiKey(
                id="k1",
                service_id="svc-1",
                environment="dev",
                name="Future Key",
                revoked=False,
                expiry_date=future_expiry,
            )
        )
        await session.commit()

    count = await mark_stale_api_keys_revoked([], "dev", "svc-1")
    assert count == 1

    async with get_session() as session:
        row = (await session.execute(select(ApiKey).where(ApiKey.id == "k1"))).scalar_one()
        assert row.revoked is True
        assert row.expiry_date != future_expiry
        expiry = datetime.fromisoformat(row.expiry_date)
        assert expiry.tzinfo is not None


# ===================================================================
# Service Callbacks
# ===================================================================


@pytest.mark.asyncio
async def test_upsert_service_callbacks(initialized_db):
    raw = [
        {
            "id": "cb-1",
            "service_id": "svc-1",
            "url": "https://example.com/callback",
            "callback_type": "delivery_status",
            "callback_channel": "webhook",
            "created_at": "2024-01-01T00:00:00Z",
            "updated_at": None,
            "updated_by_id": "user-1",
            "notification_statuses": ["delivered", "failed"],
            "include_provider_payload": False,
        }
    ]
    await upsert_service_callbacks(raw, "dev", "svc-1")

    async with get_session() as session:
        record = (await session.execute(select(ServiceCallback).where(ServiceCallback.id == "cb-1"))).scalar_one()
        assert record.service_id == "svc-1"
        assert record.url == "https://example.com/callback"
        assert record.callback_type == "delivery_status"
        assert record.callback_channel == "webhook"
        assert record.notification_statuses == ["delivered", "failed"]
        assert record.include_provider_payload is False
        assert record.environment == "dev"


@pytest.mark.asyncio
async def test_upsert_service_callbacks_uses_fallback_service_id(initialized_db):
    raw = [{"id": "cb-2", "url": "https://example.com/cb"}]
    await upsert_service_callbacks(raw, "dev", "svc-fallback")

    async with get_session() as session:
        record = (await session.execute(select(ServiceCallback).where(ServiceCallback.id == "cb-2"))).scalar_one()
        assert record.service_id == "svc-fallback"


@pytest.mark.asyncio
async def test_upsert_service_callbacks_null_service_id_uses_fallback(initialized_db):
    # ``dict.get(key, default)`` only applies the default when the key is ABSENT, so a
    # present-but-null service_id would otherwise write None into a NOT NULL column and
    # abort the whole batch with an IntegrityError.
    raw = [{"id": "cb-null-sid", "service_id": None, "url": "https://example.com/cb"}]
    await upsert_service_callbacks(raw, "dev", "svc-fallback")

    async with get_session() as session:
        record = (
            await session.execute(select(ServiceCallback).where(ServiceCallback.id == "cb-null-sid"))
        ).scalar_one()
        assert record.service_id == "svc-fallback"


@pytest.mark.asyncio
async def test_upsert_service_callbacks_empty_service_id_uses_fallback(initialized_db):
    raw = [{"id": "cb-empty-sid", "service_id": "", "url": "https://example.com/cb"}]
    await upsert_service_callbacks(raw, "dev", "svc-fallback")

    async with get_session() as session:
        record = (
            await session.execute(select(ServiceCallback).where(ServiceCallback.id == "cb-empty-sid"))
        ).scalar_one()
        assert record.service_id == "svc-fallback"


@pytest.mark.asyncio
async def test_upsert_service_callbacks_updates_existing(initialized_db):
    raw = [
        {
            "id": "cb-1",
            "service_id": "svc-1",
            "url": "https://example.com/old",
            "callback_type": "delivery_status",
            "callback_channel": "webhook",
        }
    ]
    await upsert_service_callbacks(raw, "dev", "svc-1")

    raw[0]["url"] = "https://example.com/new"
    await upsert_service_callbacks(raw, "dev", "svc-1")

    async with get_session() as session:
        record = (await session.execute(select(ServiceCallback).where(ServiceCallback.id == "cb-1"))).scalar_one()
        assert record.url == "https://example.com/new"


@pytest.mark.asyncio
async def test_upsert_service_callbacks_skips_row_with_missing_id_key(initialized_db, caplog):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        await session.commit()

    raw = [
        {"id": "cb-1", "service_id": "svc-1", "url": "https://example.com/a"},
        {"service_id": "svc-1", "url": "https://example.com/no-id"},
    ]
    with caplog.at_level(logging.WARNING, logger="app.repository"):
        await upsert_service_callbacks(raw, "dev", "svc-1")

    stored = await list_service_callbacks(service_id="svc-1", environment="dev")
    assert [c.id for c in stored] == ["cb-1"]
    assert "Skipping service callback without an id for service svc-1 in dev" in caplog.text


@pytest.mark.asyncio
async def test_upsert_service_callbacks_skips_row_with_none_id(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        await session.commit()

    raw = [
        {"id": "cb-1", "service_id": "svc-1", "url": "https://example.com/a"},
        {"id": None, "service_id": "svc-1", "url": "https://example.com/none"},
    ]
    await upsert_service_callbacks(raw, "dev", "svc-1")

    stored = await list_service_callbacks(service_id="svc-1", environment="dev")
    assert [c.id for c in stored] == ["cb-1"]


@pytest.mark.asyncio
async def test_upsert_service_callbacks_skips_row_with_empty_string_id(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        await session.commit()

    raw = [
        {"id": "cb-1", "service_id": "svc-1", "url": "https://example.com/a"},
        {"id": "", "service_id": "svc-1", "url": "https://example.com/empty"},
    ]
    await upsert_service_callbacks(raw, "dev", "svc-1")

    stored = await list_service_callbacks(service_id="svc-1", environment="dev")
    assert [c.id for c in stored] == ["cb-1"]


@pytest.mark.asyncio
async def test_upsert_service_callbacks_bad_row_does_not_abort_batch(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        await session.commit()

    raw = [
        {"id": "cb-1", "service_id": "svc-1", "url": "https://example.com/a"},
        {"service_id": "svc-1", "url": "https://example.com/no-id"},
        {"id": "cb-2", "service_id": "svc-1", "url": "https://example.com/b"},
        {"id": None, "service_id": "svc-1", "url": "https://example.com/none"},
        {"id": "cb-3", "service_id": "svc-1", "url": "https://example.com/c"},
    ]
    await upsert_service_callbacks(raw, "dev", "svc-1")

    stored = await list_service_callbacks(service_id="svc-1", environment="dev")
    assert sorted(c.id for c in stored) == ["cb-1", "cb-2", "cb-3"]
    assert sorted(c.url for c in stored) == [
        "https://example.com/a",
        "https://example.com/b",
        "https://example.com/c",
    ]


@pytest.mark.asyncio
async def test_list_service_callbacks_all(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="staging"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="staging", service_id="svc-2", url="https://b.com"))
        await session.commit()

    callbacks = await list_service_callbacks()
    assert len(callbacks) == 2


@pytest.mark.asyncio
async def test_list_service_callbacks_by_service_id(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-2", url="https://b.com"))
        await session.commit()

    callbacks = await list_service_callbacks(service_id="svc-1")
    assert len(callbacks) == 1
    assert callbacks[0].id == "cb-1"


@pytest.mark.asyncio
async def test_list_service_callbacks_by_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="staging"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="staging", service_id="svc-1", url="https://b.com"))
        await session.commit()

    callbacks = await list_service_callbacks(environment="dev")
    assert len(callbacks) == 1
    assert callbacks[0].id == "cb-1"


@pytest.mark.asyncio
async def test_list_service_callbacks_by_multiple_services(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(Service(id="svc-3", name="Svc3", active=True, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-2", url="https://b.com"))
        session.add(ServiceCallback(id="cb-3", environment="dev", service_id="svc-3", url="https://c.com"))
        await session.commit()

    callbacks = await list_service_callbacks(service_id=["svc-1", "svc-2"])
    assert len(callbacks) == 2
    assert {cb.id for cb in callbacks} == {"cb-1", "cb-2"}


@pytest.mark.asyncio
async def test_clear_table_data_service_callbacks(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="staging"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="staging", service_id="svc-1", url="https://b.com"))
        await session.commit()

    count = await clear_table_data("service_callbacks", environment="dev")
    assert count == 1

    callbacks = await list_service_callbacks()
    assert len(callbacks) == 1
    assert callbacks[0].environment == "staging"


@pytest.mark.asyncio
async def test_archived_services_excluded_from_entity_queries(initialized_db):
    """Entities belonging to archived services should not be returned by list functions."""
    async with get_session() as session:
        session.add(Service(id="svc-active", name="Active Service", active=True, environment="dev"))
        session.add(Service(id="svc-archived", name="_archive_Old Service", active=False, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-active", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-archived", url="https://b.com"))
        session.add(
            Template(
                id="t1",
                environment="dev",
                service_id="svc-active",
                name="T1",
                template_type="email",
                content="Hello",
            )
        )
        session.add(
            Template(
                id="t2",
                environment="dev",
                service_id="svc-archived",
                name="T2",
                template_type="sms",
                content="Hi",
            )
        )
        session.add(ApiKey(id="k1", environment="dev", service_id="svc-active", name="Key 1"))
        session.add(ApiKey(id="k2", environment="dev", service_id="svc-archived", name="Key 2"))
        session.add(SmsSender(id="s1", environment="dev", service_id="svc-active", sms_sender="+111"))
        session.add(SmsSender(id="s2", environment="dev", service_id="svc-archived", sms_sender="+222"))
        session.add(InboundNumber(id="n1", environment="dev", service_id="svc-active", number="+1111"))
        session.add(InboundNumber(id="n2", environment="dev", service_id="svc-archived", number="+2222"))
        await session.commit()

    callbacks = await list_service_callbacks(environment="dev")
    assert [cb.id for cb in callbacks] == ["cb-1"]

    templates = await list_templates(environment="dev")
    assert [t.id for t in templates] == ["t1"]

    keys = await list_api_keys(environment="dev")
    assert [k.id for k in keys] == ["k1"]

    senders = await list_sms_senders(environment="dev")
    assert [s.id for s in senders] == ["s1"]

    numbers = await list_inbound_numbers(environment="dev")
    assert [n.id for n in numbers] == ["n1"]


@pytest.mark.asyncio
async def test_archive_prefix_is_matched_literally_not_as_a_wildcard(initialized_db):
    """``_`` in the archive prefix must be a literal underscore, not a LIKE wildcard.

    ``list_service_callbacks`` is used as the probe because it applies a bare
    ``IN (_active_service_ids)`` with no Python ``_is_archived`` post-filter and no
    OR-NULL branch, so the assertion isolates the subquery's LIKE pattern.
    """
    async with get_session() as session:
        session.add(Service(id="svc-archived", name="_archive_Old Service", active=False, environment="dev"))
        session.add(Service(id="svc-lookalike", name="Zarchive Test", active=True, environment="dev"))
        session.add(Service(id="svc-normal", name="Normal Service", active=True, environment="dev"))
        session.add(
            ServiceCallback(id="cb-archived", environment="dev", service_id="svc-archived", url="https://a.com")
        )
        session.add(
            ServiceCallback(id="cb-lookalike", environment="dev", service_id="svc-lookalike", url="https://b.com")
        )
        session.add(ServiceCallback(id="cb-normal", environment="dev", service_id="svc-normal", url="https://c.com"))
        await session.commit()

    callbacks = await list_service_callbacks(environment="dev")

    # A literal "_archive" prefix is still excluded, and an ordinary name is unaffected.
    # "Zarchive Test" only matched because LIKE treats "_" as "any single character".
    assert sorted(cb.id for cb in callbacks) == ["cb-lookalike", "cb-normal"]


@pytest.mark.asyncio
async def test_delete_service_callback_removes_row(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-1", url="https://b.com"))
        await session.commit()

    assert await delete_service_callback("cb-1", "dev") is True

    remaining = await list_service_callbacks(service_id="svc-1", environment="dev")
    assert [cb.id for cb in remaining] == ["cb-2"]


@pytest.mark.asyncio
async def test_delete_service_callback_returns_false_when_absent(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        await session.commit()

    assert await delete_service_callback("missing", "dev") is False


@pytest.mark.asyncio
async def test_delete_service_callback_is_scoped_to_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="staging"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-1", environment="staging", service_id="svc-1", url="https://a.com"))
        await session.commit()

    assert await delete_service_callback("cb-1", "dev") is True

    assert await list_service_callbacks(service_id="svc-1", environment="dev") == []
    staging = await list_service_callbacks(service_id="svc-1", environment="staging")
    assert [cb.id for cb in staging] == ["cb-1"]


@pytest.mark.asyncio
async def test_prune_service_callbacks_removes_absent_ids(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-1", url="https://b.com"))
        await session.commit()

    removed = await prune_service_callbacks("svc-1", "dev", ["cb-1"])

    assert removed == 1
    remaining = await list_service_callbacks(service_id="svc-1", environment="dev")
    assert [cb.id for cb in remaining] == ["cb-1"]


@pytest.mark.asyncio
async def test_prune_service_callbacks_keeps_everything_when_all_present(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        await session.commit()

    assert await prune_service_callbacks("svc-1", "dev", ["cb-1"]) == 0
    assert len(await list_service_callbacks(service_id="svc-1", environment="dev")) == 1


@pytest.mark.asyncio
async def test_prune_service_callbacks_empty_keep_ids_removes_all(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-1", url="https://b.com"))
        await session.commit()

    assert await prune_service_callbacks("svc-1", "dev", []) == 2
    assert await list_service_callbacks(service_id="svc-1", environment="dev") == []


@pytest.mark.asyncio
async def test_prune_service_callbacks_is_scoped_to_service_and_environment(initialized_db):
    async with get_session() as session:
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="dev"))
        session.add(Service(id="svc-2", name="Svc2", active=True, environment="dev"))
        session.add(Service(id="svc-1", name="Svc1", active=True, environment="staging"))
        session.add(ServiceCallback(id="cb-1", environment="dev", service_id="svc-1", url="https://a.com"))
        session.add(ServiceCallback(id="cb-2", environment="dev", service_id="svc-2", url="https://b.com"))
        session.add(ServiceCallback(id="cb-3", environment="staging", service_id="svc-1", url="https://c.com"))
        await session.commit()

    assert await prune_service_callbacks("svc-1", "dev", []) == 1

    assert await list_service_callbacks(service_id="svc-1", environment="dev") == []
    assert len(await list_service_callbacks(service_id="svc-2", environment="dev")) == 1
    assert len(await list_service_callbacks(service_id="svc-1", environment="staging")) == 1


class TestUpdateServicePermissions:
    @pytest.mark.asyncio
    async def test_writes_json_array(self, initialized_db):
        from app.repository import list_services, update_service_permissions, upsert_services

        await upsert_services([{"id": "svc-1", "name": "VEText", "permissions": ["email"]}], "production")
        assert await update_service_permissions("svc-1", ["email", "sms"], "production") is True

        rows = await list_services("production")
        assert json.loads(rows[0].permissions) == ["email", "sms"]

    @pytest.mark.asyncio
    async def test_writes_empty_array(self, initialized_db):
        from app.repository import list_services, update_service_permissions, upsert_services

        await upsert_services([{"id": "svc-1", "name": "VEText", "permissions": ["email"]}], "production")
        assert await update_service_permissions("svc-1", [], "production") is True

        rows = await list_services("production")
        assert json.loads(rows[0].permissions) == []

    @pytest.mark.asyncio
    async def test_returns_false_when_row_is_missing(self, initialized_db):
        from app.repository import update_service_permissions

        assert await update_service_permissions("nope", ["email"], "production") is False

    @pytest.mark.asyncio
    async def test_returns_false_when_the_row_belongs_to_another_environment(self, initialized_db):
        from app.repository import list_services, update_service_permissions, upsert_services

        await upsert_services([{"id": "svc-1", "name": "VEText", "permissions": ["email"]}], "staging")

        assert await update_service_permissions("svc-1", ["push"], "production") is False
        assert json.loads((await list_services("staging"))[0].permissions) == ["email"]

    @pytest.mark.asyncio
    async def test_does_not_touch_other_environments(self, initialized_db):
        from app.repository import list_services, update_service_permissions, upsert_services

        await upsert_services([{"id": "svc-1", "name": "VEText", "permissions": ["email"]}], "production")
        await upsert_services([{"id": "svc-1", "name": "VEText", "permissions": ["email"]}], "staging")

        # Both environments are written with distinct values so the assertions fail no
        # matter which row an unscoped query would happen to select first.
        assert await update_service_permissions("svc-1", ["push"], "production") is True
        assert await update_service_permissions("svc-1", ["sms"], "staging") is True

        assert json.loads((await list_services("production"))[0].permissions) == ["push"]
        assert json.loads((await list_services("staging"))[0].permissions) == ["sms"]


class TestListUsersCache:
    """``list_users`` decrypts every row, so results are memoised for 12 hours or
    until the users table is written, whichever comes first."""

    @staticmethod
    async def _add_user(user_id: str, environment: str, email: str) -> None:
        async with get_session() as session:
            session.add(User(id=user_id, environment=environment, email_address=email, name=user_id))
            await session.commit()

    @pytest.mark.asyncio
    async def test_second_call_within_ttl_does_not_requery(self, initialized_db):
        await self._add_user("u1", "dev", "u1@test.com")
        first = await list_users(environment="dev")
        assert [u.id for u in first] == ["u1"]

        # Written behind the cache's back; a cached read must not see it.
        await self._add_user("u2", "dev", "u2@test.com")
        second = await list_users(environment="dev")
        assert [u.id for u in second] == ["u1"]

    @pytest.mark.asyncio
    async def test_different_environments_do_not_collide(self, initialized_db):
        await self._add_user("u1", "dev", "u1@test.com")
        await self._add_user("u2", "prod", "u2@test.com")

        assert [u.id for u in await list_users(environment="dev")] == ["u1"]
        assert [u.id for u in await list_users(environment="prod")] == ["u2"]

    @pytest.mark.asyncio
    async def test_environment_order_shares_one_entry(self, initialized_db):
        await self._add_user("u1", "dev", "u1@test.com")
        await list_users(environment=["dev", "prod"])

        await self._add_user("u2", "prod", "u2@test.com")
        # Reversed order must resolve to the same key, so the new row stays hidden.
        assert [u.id for u in await list_users(environment=["prod", "dev"])] == ["u1"]

    @pytest.mark.asyncio
    async def test_encryption_none_does_not_reuse_encrypted_entry(self, initialized_db):
        encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
        async with get_session() as session:
            session.add(
                User(
                    id="u1",
                    environment="dev",
                    email_address=await encryption.encrypt("u1@test.com"),
                    name=await encryption.encrypt("User One"),
                )
            )
            await session.commit()

        decrypted = await list_users(environment="dev", encryption=encryption)
        assert decrypted[0].email_address == "u1@test.com"

        # Without an EncryptionManager the call must still refuse encrypted data
        # rather than being served the decrypted entry.
        with pytest.raises(ValueError, match="EncryptionManager is required"):
            await list_users(environment="dev")

    @pytest.mark.asyncio
    async def test_entry_expires_after_ttl(self, initialized_db, monkeypatch):
        clock = {"now": 1000.0}
        monkeypatch.setattr(repository.time, "monotonic", lambda: clock["now"])

        await self._add_user("u1", "dev", "u1@test.com")
        await list_users(environment="dev")

        await self._add_user("u2", "dev", "u2@test.com")
        clock["now"] += repository._USER_CACHE_TTL_SECONDS - 1
        assert [u.id for u in await list_users(environment="dev")] == ["u1"]

        clock["now"] += 2
        assert sorted(u.id for u in await list_users(environment="dev")) == ["u1", "u2"]

    @pytest.mark.asyncio
    async def test_upsert_users_invalidates_cache(self, initialized_db):
        encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
        await upsert_users([{"id": "u1", "email_address": "u1@test.com"}], "dev", encryption=encryption)
        assert [u.id for u in await list_users(environment="dev", encryption=encryption)] == ["u1"]

        await upsert_users([{"id": "u2", "email_address": "u2@test.com"}], "dev", encryption=encryption)
        users = await list_users(environment="dev", encryption=encryption)
        assert [u.id for u in users] == ["u2"]

    @pytest.mark.asyncio
    async def test_migration_invalidates_cache(self, initialized_db):
        encryption = EncryptionManager("test-key", salt_provider=DbSaltProvider())
        await self._add_user("u1", "dev", "u1@test.com")

        # Populate the cache from plaintext, then migrate the row to ciphertext.
        assert [u.id for u in await list_users(environment="dev")] == ["u1"]
        await migrate_plaintext_users_to_encrypted(encryption=encryption, environment="dev")

        # A stale entry would still satisfy the encryption=None call; a cleared one raises.
        with pytest.raises(ValueError, match="EncryptionManager is required"):
            await list_users(environment="dev")

    @pytest.mark.asyncio
    async def test_returned_list_is_a_copy(self, initialized_db):
        await self._add_user("u1", "dev", "u1@test.com")
        first = await list_users(environment="dev")
        first.clear()

        assert [u.id for u in await list_users(environment="dev")] == ["u1"]


class TestLocalKeyLinking:
    """Local keys carry the remote ``ApiKey.id`` so expiry and revoked state can be
    read from the synced ``api_keys`` row instead of being copied and going stale."""

    @staticmethod
    async def _add_remote_key(key_id: str, service_id: str, environment: str, name: str) -> None:
        async with get_session() as session:
            session.add(ApiKey(id=key_id, environment=environment, service_id=service_id, name=name))
            await session.commit()

    @staticmethod
    async def _get_local(row_id: int) -> LocalApiKey:
        async with get_session() as session:
            return await session.get(LocalApiKey, row_id)

    @pytest.mark.asyncio
    async def test_add_local_key_returns_row_id(self, initialized_db, mock_encryption):
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")
        assert isinstance(row_id, int)
        assert (await self._get_local(row_id)).key_name == "Key One"

    @pytest.mark.asyncio
    async def test_add_local_key_persists_api_key_id(self, initialized_db, mock_encryption):
        row_id = await add_local_key(
            mock_encryption, "svc-1", "dev", "Key One", "secret", "normal", api_key_id="remote-1"
        )
        assert (await self._get_local(row_id)).api_key_id == "remote-1"

    @pytest.mark.asyncio
    async def test_add_local_key_defaults_api_key_id_to_none(self, initialized_db, mock_encryption):
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")
        assert (await self._get_local(row_id)).api_key_id is None

    @pytest.mark.asyncio
    async def test_link_local_key_sets_id(self, initialized_db, mock_encryption):
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")
        assert await link_local_key(row_id, "remote-1") is True
        assert (await self._get_local(row_id)).api_key_id == "remote-1"

    @pytest.mark.asyncio
    async def test_link_local_key_missing_row(self, initialized_db):
        assert await link_local_key(9999, "remote-1") is False

    @pytest.mark.asyncio
    async def test_backfill_links_unique_name_match(self, initialized_db, mock_encryption):
        await self._add_remote_key("remote-1", "svc-1", "dev", "Key One")
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")

        assert await backfill_local_key_api_ids() == 1
        assert (await self._get_local(row_id)).api_key_id == "remote-1"

    @pytest.mark.asyncio
    async def test_backfill_skips_ambiguous_name(self, initialized_db, mock_encryption):
        # Two remote keys share a name in the same service and environment.  There is
        # no "just created" signal to break the tie, so guessing is worse than leaving
        # the secret unlinked.
        await self._add_remote_key("remote-1", "svc-1", "dev", "Key One")
        await self._add_remote_key("remote-2", "svc-1", "dev", "Key One")
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")

        assert await backfill_local_key_api_ids() == 0
        assert (await self._get_local(row_id)).api_key_id is None

    @pytest.mark.asyncio
    async def test_backfill_does_not_match_across_environments(self, initialized_db, mock_encryption):
        await self._add_remote_key("remote-1", "svc-1", "prod", "Key One")
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")

        assert await backfill_local_key_api_ids() == 0
        assert (await self._get_local(row_id)).api_key_id is None

    @pytest.mark.asyncio
    async def test_backfill_does_not_match_across_services(self, initialized_db, mock_encryption):
        await self._add_remote_key("remote-1", "svc-2", "dev", "Key One")
        row_id = await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")

        assert await backfill_local_key_api_ids() == 0
        assert (await self._get_local(row_id)).api_key_id is None

    @pytest.mark.asyncio
    async def test_backfill_leaves_already_linked_rows_alone(self, initialized_db, mock_encryption):
        await self._add_remote_key("remote-1", "svc-1", "dev", "Key One")
        row_id = await add_local_key(
            mock_encryption, "svc-1", "dev", "Key One", "secret", "normal", api_key_id="remote-original"
        )

        assert await backfill_local_key_api_ids() == 0
        assert (await self._get_local(row_id)).api_key_id == "remote-original"

    @pytest.mark.asyncio
    async def test_backfill_is_idempotent(self, initialized_db, mock_encryption):
        await self._add_remote_key("remote-1", "svc-1", "dev", "Key One")
        await add_local_key(mock_encryption, "svc-1", "dev", "Key One", "secret", "normal")

        assert await backfill_local_key_api_ids() == 1
        assert await backfill_local_key_api_ids() == 0


@pytest.mark.asyncio
async def test_update_sms_sender_provider_and_rate_interval(initialized_db):
    async with get_session() as session:
        session.add(SmsSender(id="sms-2", environment="dev", service_id="svc-1", sms_sender="+15550000000"))
        await session.commit()

    assert await update_sms_sender(
        sms_sender_id="sms-2", provider_id="prov-2", rate_limit_interval="60", environment="dev"
    )

    async with get_session() as session:
        record = (await session.execute(select(SmsSender).where(SmsSender.id == "sms-2"))).scalar_one()
        assert record.provider_id == "prov-2"
        assert record.rate_limit_interval == "60"
        assert record.sms_sender == "+15550000000"


@pytest.mark.asyncio
async def test_update_inbound_number_provider_auth_and_self_managed(initialized_db):
    async with get_session() as session:
        session.add(InboundNumber(id="n9", environment="dev", number="+15551230000", provider="pinpoint"))
        await session.commit()

    assert await update_inbound_number(
        inbound_number_id="n9", provider="twilio", auth_parameter="new-ref", self_managed=True, environment="dev"
    )

    async with get_session() as session:
        record = (await session.execute(select(InboundNumber).where(InboundNumber.id == "n9"))).scalar_one()
        assert (record.provider, record.auth_parameter, record.self_managed) == ("twilio", "new-ref", True)
        assert record.number == "+15551230000"


@pytest.mark.asyncio
async def test_update_template_provider_sets_clears_and_handles_missing(initialized_db):
    async with get_session() as session:
        session.add(
            Template(id="t1", service_id="s", environment="dev", name="T", template_type="sms", content="c", version=1)
        )
        await session.commit()

    assert await update_template_provider("t1", "dev", "prov-1", version=2) is True
    async with get_session() as session:
        row = await session.get(Template, "t1")
        assert (row.provider_id, row.version) == ("prov-1", 2)
    assert await update_template_provider("t1", "dev", None) is True
    async with get_session() as session:
        assert (await session.get(Template, "t1")).provider_id is None
    assert await update_template_provider("t1", "staging", "prov-1") is False


@pytest.mark.asyncio
async def test_upsert_templates_stores_provider_id(initialized_db):
    await upsert_templates(
        [{"id": "t1", "service": "s", "name": "T", "type": "sms", "content": "c", "provider_id": "prov-1"}], "dev"
    )
    async with get_session() as session:
        assert (await session.get(Template, "t1")).provider_id == "prov-1"


@pytest.mark.asyncio
async def test_upsert_services_stores_provider_ids(initialized_db):
    await upsert_services([{"id": "s1", "name": "S", "email_provider_id": "pe", "sms_provider_id": "ps"}], "dev")
    async with get_session() as session:
        svc = (await session.execute(select(Service).where(Service.id == "s1"))).scalars().one()
        assert (svc.email_provider_id, svc.sms_provider_id) == ("pe", "ps")
