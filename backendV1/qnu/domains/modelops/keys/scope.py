"""One credential owner per connection; connections may optionally share one key pool."""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.modelops.models import Provider, ProviderKey
from qnu.platform.errors import EntityNotFound

SHARED_KEY_OWNER_KEY = "shared_key_owner_id"


def shared_key_owner_id(provider: Provider | None) -> str | None:
    if provider is None:
        return None
    raw = (provider.extra_config or {}).get(SHARED_KEY_OWNER_KEY)
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def key_scope(provider: Provider, *, owner_id: str | None = None):
    owner = owner_id or provider.parent_id or provider.id
    if provider.is_connection:
        return ProviderKey.provider_id == owner
    return (ProviderKey.provider_id == owner) & or_(
        ProviderKey.model_ids.is_(None), ProviderKey.model_ids.contains([provider.id])
    )


async def credential_owner(db: AsyncSession, provider_id: str, *, lock: bool = False) -> Provider:
    provider = await db.get(Provider, provider_id)
    if provider is None:
        raise EntityNotFound("Không tìm thấy nhà cung cấp/model.", code="provider_not_found")
    direct_owner_id = provider.parent_id or provider.id
    direct_owner = (
        provider if direct_owner_id == provider.id else await db.get(Provider, direct_owner_id)
    )
    if direct_owner is None:
        raise EntityNotFound("Không tìm thấy nhà cung cấp/model.", code="provider_not_found")
    target_id = direct_owner_id
    shared_id = shared_key_owner_id(direct_owner)
    if shared_id and shared_id != direct_owner_id:
        shared_owner = await db.get(Provider, shared_id)
        if (
            shared_owner is not None
            and shared_owner.is_connection
            and shared_owner.provider_type == direct_owner.provider_type
            and shared_owner.base_url.rstrip("/") == direct_owner.base_url.rstrip("/")
        ):
            target_id = shared_owner.id
    stmt = select(Provider).where(Provider.id == target_id)
    if lock:
        stmt = stmt.with_for_update()
    return (await db.scalars(stmt.execution_options(populate_existing=True))).one()


async def key_scope_for(db: AsyncSession, provider: Provider):
    owner = await credential_owner(db, provider.id)
    return key_scope(provider, owner_id=owner.id)
