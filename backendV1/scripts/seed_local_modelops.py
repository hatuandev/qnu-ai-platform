"""Idempotent QNU ModelOps seed & reset separated cleanly by capability (chat, embedding, rerank, ocr)."""

from __future__ import annotations

import asyncio
import getpass
import sys
import uuid
import warnings
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.assistants.models import Assistant
from qnu.domains.identity.actor import AuthActor
from qnu.domains.identity.dev_gate import dev_admin_actor
from qnu.domains.modelops.catalog.service import catalog_service
from qnu.domains.modelops.connections import service
from qnu.domains.modelops.connections.schemas import ConnectionCreate, ConnectionModelCreate
from qnu.domains.modelops.diagnostics.router import get_diagnostic_client
from qnu.domains.modelops.keys.service import key_service
from qnu.domains.modelops.models import Provider, ProviderKey
from qnu.domains.modelops.providers.service import provider_service
from qnu.domains.modelops.reasoning import EXTRA_CONFIG_KEY, ReasoningPolicy
from qnu.domains.modelops.resilience.service import effective_policy, save_policy
from qnu.domains.modelops.schemas import DefaultsUpdateRequest, KeyCreateRequest
from qnu.platform.config import get_settings
from qnu.platform.database import AsyncSessionFactory, engine
from qnu.platform.errors import AppException, Conflict

QNU_GATEWAY = "http://100.105.13.53:8000"
QNU_KEY = "E2E_QNU_API_KEY"
LEGACY_9ROUTER_HOST = "9router"
QWEN_MODEL = "qwen3.8-27b-q4"

# Verified QNU Qwen contract (sessions 778 & 802).
QWEN_REASONING = ReasoningPolicy(
    mode="chat_template_kwarg",
    parameter="enable_thinking",
    off_value=False,
    low_value=True,
    level="off",
    verified=True,
)


@dataclass(frozen=True)
class SeedProfile:
    """Single-capability ModelOps connection & model definition."""

    name: str
    base_url: str
    api_type: str
    capability: str
    model_name: str
    timeout_seconds: int = 300


PROFILES: tuple[SeedProfile, ...] = (
    SeedProfile(
        name="QNU AI Chat (LLM)",
        base_url=QNU_GATEWAY + "/v1",
        api_type="openai_compatible",
        capability="chat",
        model_name=QWEN_MODEL,
    ),
    SeedProfile(
        name="QNU Embedding (BGE-M3)",
        base_url=QNU_GATEWAY + "/v1",
        api_type="openai_compatible",
        capability="embedding",
        model_name="bge-m3",
    ),
    SeedProfile(
        name="QNU Reranker (BGE-Reranker)",
        base_url=QNU_GATEWAY + "/v1",
        api_type="openai_compatible",
        capability="rerank",
        model_name="bge-reranker-v2-m3",
    ),
    SeedProfile(
        name="QNU MinerU OCR",
        base_url=QNU_GATEWAY + "/mineru",
        api_type="mineru",
        capability="ocr",
        model_name="mineru",
    ),
)


async def configure_qwen_runtime(db: AsyncSession, actor: AuthActor, model: Provider) -> None:
    """Apply the local Qwen reasoning & resilience contract without clobbering other policies."""
    if model.base_url.rstrip("/") != QNU_GATEWAY + "/v1" or model.model_name != QWEN_MODEL:
        return
    if (model.extra_config or {}).get(EXTRA_CONFIG_KEY) != QWEN_REASONING.model_dump(mode="json"):
        model = await provider_service.set_reasoning(db, model.id, QWEN_REASONING, actor)
    policy = effective_policy(model)
    if not policy.wait_for_completion:
        await save_policy(
            db, actor, model.id, policy.model_copy(update={"wait_for_completion": True})
        )


def _read_env_qnu_key() -> str:
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if not env_file.exists():
        return ""
    return (dotenv_values(env_file, interpolate=False).get(QNU_KEY) or "").strip()


async def _find_reusable_encrypted_key(db: AsyncSession) -> ProviderKey | None:
    """Return an existing active QNU encrypted key so local re-seed requires no interactive prompt."""
    qnu_conn_ids = list(
        (
            await db.scalars(
                select(Provider.id).where(
                    Provider.is_connection.is_(True),
                    Provider.base_url.like(f"{QNU_GATEWAY}%"),
                )
            )
        ).all()
    )
    if not qnu_conn_ids:
        return None
    return await db.scalar(
        select(ProviderKey)
        .where(
            ProviderKey.provider_id.in_(qnu_conn_ids),
            ProviderKey.status == "active",
            ProviderKey.model_ids.is_(None),
        )
        .order_by(ProviderKey.priority, ProviderKey.created_at)
        .limit(1)
    )


async def _ensure_connection_key(
    db: AsyncSession,
    actor: AuthActor,
    connection_id: str,
    template_key: ProviderKey | None,
    cached_plain_key: list[str],
) -> None:
    """Ensure the connection has an active shared API key (cloning encrypted secret if available)."""
    existing = await key_service.list_keys(db, connection_id)
    if any(k.status == "active" and k.model_ids is None for k in existing):
        return
    if template_key is not None:
        cloned = ProviderKey(
            id="key_" + uuid.uuid4().hex[:12],
            provider_id=connection_id,
            name="QNU API Key",
            secret_encrypted=template_key.secret_encrypted,
            masked_hint=template_key.masked_hint,
            status="active",
            priority=template_key.priority,
            model_ids=None,
            created_by=template_key.created_by,
        )
        db.add(cloned)
        await db.commit()
        return
    if not cached_plain_key:
        env_secret = _read_env_qnu_key()
        secret = (
            env_secret
            if 8 <= len(env_secret) <= 4096
            else getpass.getpass("API key QNU dùng chung với MinerU: ")
        )
        cached_plain_key.append(secret)
    parent = await service.get_connection(db, connection_id)
    await key_service.add_key(
        db,
        parent,
        KeyCreateRequest(name="QNU local", secret=cached_plain_key[0], priority=1),
        actor,
    )


async def _find_or_create_profile_connection(
    db: AsyncSession,
    actor: AuthActor,
    profile: SeedProfile,
) -> Provider:
    """Locate an existing dedicated connection for this profile or create a clean one."""
    by_name = await db.scalar(
        select(Provider).where(Provider.is_connection.is_(True), Provider.name == profile.name)
    )
    if by_name is not None:
        extra = dict(by_name.extra_config or {})
        extra["default_capabilities"] = [profile.capability]
        extra["api_type"] = profile.api_type
        by_name.extra_config = extra
        by_name.is_active = True
        await db.commit()
        await db.refresh(by_name)
        return by_name

    # Reuse legacy single-purpose or primary QNU connection when migrating in place.
    legacy_names = {
        "chat": ("QNU AI Server",),
        "ocr": ("QNU MinerU GPU",),
    }.get(profile.capability, ())
    for legacy_name in legacy_names:
        legacy = await db.scalar(
            select(Provider).where(Provider.is_connection.is_(True), Provider.name == legacy_name)
        )
        if legacy is not None:
            legacy.name = profile.name
            legacy.is_active = True
            extra = dict(legacy.extra_config or {})
            extra["default_capabilities"] = [profile.capability]
            extra["api_type"] = profile.api_type
            legacy.extra_config = extra
            await db.commit()
            await db.refresh(legacy)
            return legacy

    created = await service.save_connection(
        db,
        actor,
        ConnectionCreate(
            name=profile.name,
            base_url=profile.base_url,
            family="qnu",
            api_type=profile.api_type,
            capabilities=[profile.capability],
            timeout_seconds=profile.timeout_seconds,
        ),
    )
    return await service.get_connection(db, created.id)


async def _ensure_profile_model(
    db: AsyncSession,
    actor: AuthActor,
    connection: Provider,
    profile: SeedProfile,
    client=None,
) -> Provider:
    """Attach an existing matching model to the dedicated connection (preserving FK IDs) or create one."""
    # Look for an existing child model on the same endpoint with matching model_name + capability.
    candidates = list(
        (
            await db.scalars(
                select(Provider).where(
                    Provider.is_connection.is_(False),
                    Provider.model_name == profile.model_name,
                    Provider.base_url == profile.base_url.rstrip("/"),
                )
            )
        ).all()
    )
    matching = [m for m in candidates if profile.capability in (m.capabilities or [])]
    if matching:
        model = matching[0]
        model.parent_id = connection.id
        model.name = f"{connection.name} · {profile.model_name}"
        model.capabilities = [profile.capability]
        model.is_active = True
        extra = dict(model.extra_config or {})
        extra["api_type"] = profile.api_type
        model.extra_config = extra
        await db.commit()
        await db.refresh(model)
        return model

    return await service.add_model(
        db,
        actor,
        connection.id,
        ConnectionModelCreate(model_name=profile.model_name, capabilities=[profile.capability]),
        client=client,
    )


async def _cleanup_legacy_9router(
    db: AsyncSession,
    actor: AuthActor,
    fallback_chat_provider_id: str,
) -> list[str]:
    """Repoint assistants away from legacy 9router proxy and delete (or deactivate if referenced)."""
    actions: list[str] = []
    conns = list(
        (
            await db.scalars(
                select(Provider).where(Provider.is_connection.is_(True))
            )
        ).all()
    )
    legacy_conns = [
        c
        for c in conns
        if LEGACY_9ROUTER_HOST in (c.name or "").lower()
        or LEGACY_9ROUTER_HOST in (c.base_url or "").lower()
    ]
    for conn in legacy_conns:
        child_models = list(
            (await db.scalars(select(Provider).where(Provider.parent_id == conn.id))).all()
        )
        child_ids = {m.id for m in child_models}
        if child_ids:
            assistants = list(
                (
                    await db.scalars(
                        select(Assistant).where(Assistant.chat_provider_id.in_(child_ids))
                    )
                ).all()
            )
            for assistant in assistants:
                assistant.chat_provider_id = fallback_chat_provider_id
                actions.append(f"repointed assistant '{assistant.name}' -> {fallback_chat_provider_id}")
            if assistants:
                await db.commit()
        try:
            await service.delete_connection(db, actor, conn.id)
            actions.append(f"deleted legacy connection '{conn.name}'")
        except Conflict:
            conn.is_active = False
            for m in child_models:
                m.is_active = False
            await db.commit()
            actions.append(f"deactivated referenced legacy connection '{conn.name}'")
    return actions


async def reset_and_seed(
    db: AsyncSession,
    actor: AuthActor,
    *,
    client=None,
) -> dict[str, str]:
    """Idempotently separate QNU ModelOps into 4 clean capability connections and remove 9router."""
    template_key = await _find_reusable_encrypted_key(db)
    cached_plain_key: list[str] = []
    defaults: dict[str, str] = {}

    for profile in PROFILES:
        connection = await _find_or_create_profile_connection(db, actor, profile)
        await _ensure_connection_key(db, actor, connection.id, template_key, cached_plain_key)
        model = await _ensure_profile_model(db, actor, connection, profile, client=client)
        await configure_qwen_runtime(db, actor, model)
        defaults[f"{profile.capability}_provider_id"] = model.id

    current = await catalog_service.get_defaults(db)
    if current is None or any(getattr(current, k) != v for k, v in defaults.items()):
        await catalog_service.update_defaults(db, DefaultsUpdateRequest(**defaults), actor)

    cleanup_notes = await _cleanup_legacy_9router(db, actor, defaults["chat_provider_id"])
    for note in cleanup_notes:
        print(f"[cleanup] {note}")
    return defaults


async def seed() -> None:
    actor = dev_admin_actor()
    client = get_diagnostic_client()
    async with AsyncSessionFactory() as db:
        defaults = await reset_and_seed(db, actor, client=client)
        for profile in PROFILES:
            print(
                f"[{profile.capability.upper()}] {profile.name} -> {profile.model_name} "
                f"({defaults[f'{profile.capability}_provider_id']})"
            )


async def main() -> int:
    settings = get_settings()
    if (
        settings.ENVIRONMENT.lower() != "development"
        or not settings.DEV_AUTH_ENABLED
        or make_url(settings.DATABASE_URL).host not in {"localhost", "127.0.0.1", "::1"}
    ):
        print("Seed chỉ dành cho DB development trên máy local.", file=sys.stderr)
        return 2
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            await seed()
    except AppException as exc:
        print(f"Seed dừng: {exc.code}. Sửa cấu hình rồi chạy lại.", file=sys.stderr)
        return 1
    except (ValueError, EOFError, getpass.GetPassWarning):
        print(
            "Seed dừng. Kiểm tra kết nối ModelOps hoặc nhập khóa ẩn trong terminal.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        print(f"Seed dừng ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
