"""Safe ModelOps configuration export and import (connections, models, and defaults).

Plaintext API keys are never exported. Existing encrypted credentials are preserved
during merge imports unless a caller explicitly supplies a new plaintext key in the
uploaded bundle (which is immediately encrypted at rest and never echoed back).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.identity.dev_gate import verify_actor_password
from qnu.domains.modelops.access import require_model_admin
from qnu.domains.modelops.audit import record_event
from qnu.domains.modelops.keys.service import mask_secret
from qnu.domains.modelops.models import (
    DEFAULT_ROW_ID,
    ModelDefaults,
    Provider,
    ProviderKey,
    ProviderKeyAudit,
    utcnow,
)
from qnu.domains.modelops.resilience.service import POLICY_KEY as RESILIENCE_KEY
from qnu.domains.modelops.resilience.service import identity as resilience_identity
from qnu.domains.workspaces.access import actor_ref
from qnu.platform.crypto import decrypt, encrypt
from qnu.platform.errors import AppException

CONFIG_SCHEMA_VERSION = "qnu.modelops.config/v1"
VALID_PROVIDER_TYPES = frozenset(
    {"openai_compatible", "gemini", "local", "ollama", "llamacpp", "mineru", "mistral"}
)
VALID_CAPABILITIES = frozenset({"chat", "embedding", "rerank", "ocr"})
VALID_CONNECTION_FAMILIES = frozenset({"openai", "gemini", "qnu", "custom", "anthropic"})


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class ExportedKeyItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=120)
    masked_hint: str | None = Field(default=None, max_length=64)
    priority: int = Field(default=5, ge=1, le=100)
    status: Literal["active", "revoked"] = "active"
    has_secret: bool = True
    # Always null on export; an admin migrating to a fresh server may optionally fill it before import.
    api_key: str | None = Field(default=None, max_length=2000)


class ExportedConnection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=255)
    provider_type: str = Field(min_length=1, max_length=32)
    base_url: str = Field(min_length=1, max_length=1024)
    capabilities: list[str] = Field(default_factory=list)
    is_active: bool = True
    priority: int = Field(default=5, ge=1, le=100)
    timeout_seconds: int = Field(default=30, ge=1, le=3600)
    extra_config: dict[str, Any] = Field(default_factory=dict)
    keys: list[ExportedKeyItem] = Field(default_factory=list)


class ExportedModel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=255)
    parent_name: str | None = Field(default=None, max_length=255)
    provider_type: str = Field(min_length=1, max_length=32)
    base_url: str = Field(min_length=1, max_length=1024)
    model_name: str = Field(min_length=1, max_length=200)
    capabilities: list[str] = Field(default_factory=list)
    is_active: bool = True
    priority: int = Field(default=5, ge=1, le=100)
    timeout_seconds: int = Field(default=30, ge=1, le=3600)
    extra_config: dict[str, Any] = Field(default_factory=dict)
    keys: list[ExportedKeyItem] = Field(default_factory=list)


class ExportedDefaults(BaseModel):
    model_config = ConfigDict(extra="ignore")
    chat_provider_name: str | None = None
    chat_model: str | None = None
    embedding_provider_name: str | None = None
    embedding_model: str | None = None
    rerank_provider_name: str | None = None
    rerank_model: str | None = None
    ocr_provider_name: str | None = None
    ocr_model: str | None = None
    document_provider_name: str | None = None
    document_mode: str | None = None
    document_concurrency: dict[str, int] | None = None
    document_models: list[dict[str, Any]] | None = None


class ModelOpsConfigBundle(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: str = Field(default=CONFIG_SCHEMA_VERSION)
    exported_at: str | None = None
    note: str = (
        "Khóa API không được xuất dạng rõ vì lý do bảo mật. Khi nhập lại trên máy chủ hiện tại, "
        "hệ thống tự giữ nguyên khóa đã mã hóa; nếu triển khai sang máy chủ mới, có thể nhập khóa "
        "sau trong mục Nhà cung cấp hoặc điền vào trường api_key trước khi nhập."
    )
    connections: list[ExportedConnection] = Field(default_factory=list)
    models: list[ExportedModel] = Field(default_factory=list)
    defaults: ExportedDefaults = Field(default_factory=ExportedDefaults)


class ConfigExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_secrets: bool = True
    password: str | None = Field(default=None, max_length=256)


class ConfigImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: ModelOpsConfigBundle
    mode: Literal["merge", "skip_existing"] = "merge"
    apply_defaults: bool = True
    dry_run: bool = False


class ConfigImportReport(BaseModel):
    dry_run: bool
    mode: Literal["merge", "skip_existing"]
    connections_created: list[str] = Field(default_factory=list)
    connections_updated: list[str] = Field(default_factory=list)
    connections_skipped: list[str] = Field(default_factory=list)
    models_created: list[str] = Field(default_factory=list)
    models_updated: list[str] = Field(default_factory=list)
    models_skipped: list[str] = Field(default_factory=list)
    keys_imported: int = 0
    providers_needing_keys: list[str] = Field(default_factory=list)
    defaults_applied: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _stamp_resilience_identity(provider: Provider) -> None:
    """Ensure imported resilience_v1 carries the current provider identity so read_policy stays configured."""
    if not isinstance(provider.extra_config, dict):
        return
    saved = provider.extra_config.get(RESILIENCE_KEY)
    if isinstance(saved, dict) and isinstance(saved.get("policy"), dict):
        updated = dict(provider.extra_config)
        updated[RESILIENCE_KEY] = {**saved, "identity": resilience_identity(provider)}
        provider.extra_config = updated


def _clean_extra_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    cleaned = {
        k: v
        for k, v in raw.items()
        if "secret" not in k.lower() and "api_key" not in k.lower() and "password" not in k.lower()
    }
    if "connection_family" in cleaned and cleaned["connection_family"] not in VALID_CONNECTION_FAMILIES:
        cleaned["connection_family"] = "custom"
    return cleaned


def _validate_provider_fields(name: str, provider_type: str, capabilities: list[str]) -> list[str]:
    if provider_type not in VALID_PROVIDER_TYPES:
        raise AppException(
            f"Loại nhà cung cấp '{provider_type}' không hợp lệ cho '{name}'.",
            code="modelops_config_invalid",
            status_code=422,
        )
    cleaned_caps = [c for c in capabilities if c in VALID_CAPABILITIES]
    if capabilities and not cleaned_caps:
        raise AppException(
            f"Danh sách capabilities không hợp lệ cho '{name}'.",
            code="modelops_config_invalid",
            status_code=422,
        )
    return cleaned_caps


async def export_config(
    db: AsyncSession,
    actor: AuthActor,
    *,
    include_secrets: bool = False,
    password: str | None = None,
) -> ModelOpsConfigBundle:
    """Export ModelOps connections, models, and defaults.

    When ``include_secrets`` is True, the caller's current login password is verified
    before decrypting stored API keys for portable backup/migration.
    """
    require_model_admin(actor)
    if include_secrets:
        verify_actor_password(actor, password or "")

    providers = list(
        (
            await db.scalars(
                select(Provider).order_by(
                    Provider.is_connection.desc(), Provider.priority.asc(), Provider.name.asc()
                )
            )
        ).all()
    )
    by_id = {p.id: p for p in providers}

    keys = list(
        (
            await db.scalars(
                select(ProviderKey)
                .where(ProviderKey.status == "active")
                .order_by(ProviderKey.priority.asc(), ProviderKey.created_at.asc())
            )
        ).all()
    )
    keys_by_provider: dict[str, list[ExportedKeyItem]] = {}
    for k in keys:
        plain_key = decrypt(k.secret_encrypted) if include_secrets else None
        keys_by_provider.setdefault(k.provider_id, []).append(
            ExportedKeyItem(
                name=k.name,
                masked_hint=k.masked_hint,
                priority=k.priority,
                status=k.status,
                has_secret=True,
                api_key=plain_key,
            )
        )

    connections: list[ExportedConnection] = []
    models: list[ExportedModel] = []
    for p in providers:
        if p.is_connection:
            connections.append(
                ExportedConnection(
                    name=p.name,
                    provider_type=p.provider_type,
                    base_url=p.base_url,
                    capabilities=list(p.capabilities or []),
                    is_active=p.is_active,
                    priority=p.priority,
                    timeout_seconds=p.timeout_seconds,
                    extra_config=_clean_extra_config(p.extra_config),
                    keys=keys_by_provider.get(p.id, []),
                )
            )
        else:
            parent = by_id.get(p.parent_id) if p.parent_id else None
            models.append(
                ExportedModel(
                    name=p.name,
                    parent_name=parent.name if parent else None,
                    provider_type=p.provider_type,
                    base_url=p.base_url,
                    model_name=p.model_name,
                    capabilities=list(p.capabilities or []),
                    is_active=p.is_active,
                    priority=p.priority,
                    timeout_seconds=p.timeout_seconds,
                    extra_config=_clean_extra_config(p.extra_config),
                    keys=keys_by_provider.get(p.id, []),
                )
            )

    defaults_row = await db.get(ModelDefaults, DEFAULT_ROW_ID)
    defaults = ExportedDefaults()
    if defaults_row is not None:

        def _pname(pid: str | None) -> str | None:
            p = by_id.get(pid) if pid else None
            return p.name if p else None

        doc_concurrency_out = None
        if isinstance(defaults_row.document_concurrency, dict):
            doc_concurrency_out = {
                (_pname(str(pid)) or str(pid)): int(val)
                for pid, val in defaults_row.document_concurrency.items()
            }

        doc_models_out = None
        if isinstance(defaults_row.document_models, list):
            doc_models_out = []
            for entry in defaults_row.document_models:
                if not isinstance(entry, dict):
                    continue
                item = dict(entry)
                if pid := item.get("provider_id"):
                    item["provider_name"] = _pname(str(pid))
                    item.pop("provider_id", None)
                doc_models_out.append(item)

        defaults = ExportedDefaults(
            chat_provider_name=_pname(defaults_row.chat_provider_id),
            chat_model=defaults_row.chat_model,
            embedding_provider_name=_pname(defaults_row.embedding_provider_id),
            embedding_model=defaults_row.embedding_model,
            rerank_provider_name=_pname(defaults_row.rerank_provider_id),
            rerank_model=defaults_row.rerank_model,
            ocr_provider_name=_pname(defaults_row.ocr_provider_id),
            ocr_model=defaults_row.ocr_model,
            document_provider_name=_pname(defaults_row.document_provider_id),
            document_mode=defaults_row.document_mode,
            document_concurrency=doc_concurrency_out,
            document_models=doc_models_out,
        )

    record_event(
        db,
        actor,
        "modelops.config_exported",
        fields=[
            f"connections:{len(connections)}",
            f"models:{len(models)}",
            f"include_secrets:{include_secrets}",
        ],
    )
    await db.commit()

    export_note = (
        "Tệp này chứa khóa API dạng rõ theo yêu cầu sao lưu của quản trị viên. "
        "Vui lòng lưu trữ bảo mật và không chia sẻ công khai."
        if include_secrets
        else (
            "Khóa API không được xuất dạng rõ vì lý do bảo mật. Khi nhập lại trên máy chủ hiện tại, "
            "hệ thống tự giữ nguyên khóa đã mã hóa; nếu triển khai sang máy chủ mới, có thể nhập khóa "
            "sau trong mục Nhà cung cấp hoặc xuất lại bản có xác nhận mật khẩu."
        )
    )

    return ModelOpsConfigBundle(
        schema_version=CONFIG_SCHEMA_VERSION,
        exported_at=utcnow().isoformat(),
        note=export_note,
        connections=connections,
        models=models,
        defaults=defaults,
    )


async def import_config(
    db: AsyncSession, req: ConfigImportRequest, actor: AuthActor
) -> ConfigImportReport:
    """Preview (dry_run=True) or apply a ModelOps configuration bundle."""
    require_model_admin(actor)
    bundle = req.config
    if bundle.schema_version != CONFIG_SCHEMA_VERSION:
        raise AppException(
            f"Phiên bản tệp cấu hình '{bundle.schema_version}' không được hỗ trợ "
            f"(yêu cầu '{CONFIG_SCHEMA_VERSION}').",
            code="modelops_config_version_unsupported",
            status_code=422,
        )

    report = ConfigImportReport(dry_run=req.dry_run, mode=req.mode)
    existing_rows = list((await db.scalars(select(Provider))).all())
    by_name: dict[str, Provider] = {p.name: p for p in existing_rows}

    existing_keys_by_provider: dict[str, dict[str, ProviderKey]] = {}
    for key in (
        await db.scalars(select(ProviderKey).where(ProviderKey.status == "active"))
    ).all():
        existing_keys_by_provider.setdefault(key.provider_id, {})[key.name] = key

    actor_str = actor_ref(actor) or None

    def _add_keys(provider: Provider, key_items: list[ExportedKeyItem], *, is_new: bool) -> None:
        supplied = [k for k in key_items if k.api_key and k.api_key.strip()]
        existing_map = existing_keys_by_provider.get(provider.id, {})
        if supplied:
            for item in supplied:
                secret = item.api_key.strip()
                existing_key = existing_map.get(item.name)
                if existing_key is not None:
                    if req.mode == "skip_existing":
                        continue
                    report.keys_imported += 1
                    if not req.dry_run:
                        existing_key.secret_encrypted = encrypt(secret)
                        existing_key.masked_hint = mask_secret(secret)
                        existing_key.priority = item.priority
                        db.add(
                            ProviderKeyAudit(
                                id=_new_id("pka"),
                                provider_id=provider.id,
                                key_id=existing_key.id,
                                actor_ref=actor_str,
                                action="imported_updated",
                                reason="Cập nhật từ tệp cấu hình ModelOps",
                            )
                        )
                    continue
                report.keys_imported += 1
                if not req.dry_run:
                    key_row = ProviderKey(
                        id=_new_id("key"),
                        provider_id=provider.id,
                        name=item.name,
                        secret_encrypted=encrypt(secret),
                        masked_hint=mask_secret(secret),
                        status="active",
                        priority=item.priority,
                        created_by=actor_str,
                    )
                    existing_map[item.name] = key_row
                    existing_keys_by_provider[provider.id] = existing_map
                    db.add(key_row)
                    db.add(
                        ProviderKeyAudit(
                            id=_new_id("pka"),
                            provider_id=provider.id,
                            key_id=key_row.id,
                            actor_ref=actor_str,
                            action="imported",
                            reason="Nhập từ tệp cấu hình ModelOps",
                        )
                    )
        elif any(k.has_secret for k in key_items):
            has_existing = len(existing_map) > 0
            if is_new or not has_existing:
                report.providers_needing_keys.append(provider.name)

    # 1. Connections first so child models can bind parent_id by parent_name
    for conn in bundle.connections:
        caps = _validate_provider_fields(conn.name, conn.provider_type, conn.capabilities)
        existing = by_name.get(conn.name)
        if existing is not None:
            if not existing.is_connection:
                report.warnings.append(
                    f"Bỏ qua kết nối '{conn.name}' vì tên trùng với một mô hình đã tồn tại."
                )
                report.connections_skipped.append(conn.name)
                continue
            if req.mode == "skip_existing":
                report.connections_skipped.append(conn.name)
                continue
            report.connections_updated.append(conn.name)
            if not req.dry_run:
                existing.provider_type = conn.provider_type
                existing.base_url = conn.base_url
                existing.capabilities = caps
                existing.is_active = conn.is_active
                existing.priority = conn.priority
                existing.timeout_seconds = conn.timeout_seconds
                merged_extra = _clean_extra_config(conn.extra_config)
                if (
                    "diagnostic_history_v1" not in merged_extra
                    and isinstance(existing.extra_config, dict)
                    and "diagnostic_history_v1" in existing.extra_config
                ):
                    merged_extra["diagnostic_history_v1"] = existing.extra_config[
                        "diagnostic_history_v1"
                    ]
                existing.extra_config = merged_extra
                _stamp_resilience_identity(existing)
            _add_keys(existing, conn.keys, is_new=False)
        else:
            report.connections_created.append(conn.name)
            new_conn = Provider(
                id=_new_id("prv"),
                is_connection=True,
                parent_id=None,
                name=conn.name,
                provider_type=conn.provider_type,
                base_url=conn.base_url,
                model_name="__connection__",
                capabilities=caps,
                is_active=conn.is_active,
                priority=conn.priority,
                timeout_seconds=conn.timeout_seconds,
                extra_config=_clean_extra_config(conn.extra_config),
                created_by=actor_str,
            )
            _stamp_resilience_identity(new_conn)
            by_name[conn.name] = new_conn
            if not req.dry_run:
                db.add(new_conn)
            _add_keys(new_conn, conn.keys, is_new=True)

    if not req.dry_run:
        await db.flush()

    # 2. Models (linked to parent connection when parent_name is specified)
    for mdl in bundle.models:
        caps = _validate_provider_fields(mdl.name, mdl.provider_type, mdl.capabilities)
        parent_id: str | None = None
        if mdl.parent_name:
            parent_row = by_name.get(mdl.parent_name)
            if parent_row is not None and parent_row.is_connection:
                parent_id = parent_row.id
            else:
                report.warnings.append(
                    f"Mô hình '{mdl.name}' tham chiếu nhà cung cấp '{mdl.parent_name}' chưa có; "
                    "đã lưu ở dạng độc lập."
                )

        existing = by_name.get(mdl.name)
        if existing is not None:
            if existing.is_connection:
                report.warnings.append(
                    f"Bỏ qua mô hình '{mdl.name}' vì tên trùng với một kết nối đã tồn tại."
                )
                report.models_skipped.append(mdl.name)
                continue
            if req.mode == "skip_existing":
                report.models_skipped.append(mdl.name)
                continue
            report.models_updated.append(mdl.name)
            if not req.dry_run:
                existing.parent_id = parent_id
                existing.provider_type = mdl.provider_type
                existing.base_url = mdl.base_url
                existing.model_name = mdl.model_name
                existing.capabilities = caps
                existing.is_active = mdl.is_active
                existing.priority = mdl.priority
                existing.timeout_seconds = mdl.timeout_seconds
                existing.extra_config = _clean_extra_config(mdl.extra_config)
                _stamp_resilience_identity(existing)
            _add_keys(existing, mdl.keys, is_new=False)
        else:
            report.models_created.append(mdl.name)
            new_model = Provider(
                id=_new_id("prv"),
                is_connection=False,
                parent_id=parent_id,
                name=mdl.name,
                provider_type=mdl.provider_type,
                base_url=mdl.base_url,
                model_name=mdl.model_name,
                capabilities=caps,
                is_active=mdl.is_active,
                priority=mdl.priority,
                timeout_seconds=mdl.timeout_seconds,
                extra_config=_clean_extra_config(mdl.extra_config),
                created_by=actor_str,
            )
            _stamp_resilience_identity(new_model)
            by_name[mdl.name] = new_model
            if not req.dry_run:
                db.add(new_model)
            _add_keys(new_model, mdl.keys, is_new=True)

    # 3. System defaults (mapped by provider name)
    if req.apply_defaults:
        defaults = bundle.defaults
        defaults_row = await db.get(ModelDefaults, DEFAULT_ROW_ID)
        if defaults_row is None and not req.dry_run:
            defaults_row = ModelDefaults(id=DEFAULT_ROW_ID)
            db.add(defaults_row)

        def _resolve_model(name: str | None, label: str) -> Provider | None:
            if not name:
                return None
            found = by_name.get(name)
            if found is None or found.is_connection:
                report.warnings.append(
                    f"Không tìm thấy mô hình '{name}' để gán mặc định cho {label}."
                )
                return None
            return found

        cap_pairs = [
            ("chat", defaults.chat_provider_name, defaults.chat_model, "Chat / LLM"),
            ("embedding", defaults.embedding_provider_name, defaults.embedding_model, "Embedding"),
            ("rerank", defaults.rerank_provider_name, defaults.rerank_model, "Reranker"),
            ("ocr", defaults.ocr_provider_name, defaults.ocr_model, "OCR"),
        ]
        for cap, pname, mname, label in cap_pairs:
            if not pname:
                continue
            target = _resolve_model(pname, label)
            if target is None:
                continue
            report.defaults_applied.append(f"{label}: {target.name}")
            if not req.dry_run and defaults_row is not None:
                setattr(defaults_row, f"{cap}_provider_id", target.id)
                setattr(defaults_row, f"{cap}_model", mname or target.model_name)

        if defaults.document_provider_name:
            doc_target = _resolve_model(defaults.document_provider_name, "Xử lý văn bản")
            if doc_target is not None:
                report.defaults_applied.append(f"Xử lý văn bản: {doc_target.name}")
                if not req.dry_run and defaults_row is not None:
                    defaults_row.document_provider_id = doc_target.id
        if defaults.document_mode and not req.dry_run and defaults_row is not None:
            defaults_row.document_mode = defaults.document_mode
        if defaults.document_concurrency is not None and not req.dry_run and defaults_row is not None:
            resolved_concurrency: dict[str, int] = {}
            for key_name, val in defaults.document_concurrency.items():
                target = by_name.get(key_name)
                if target is not None and not target.is_connection:
                    resolved_concurrency[target.id] = int(val)
                else:
                    resolved_concurrency[key_name] = int(val)
            defaults_row.document_concurrency = resolved_concurrency
        if isinstance(defaults.document_models, list):
            resolved_doc_models = []
            for entry in defaults.document_models:
                if not isinstance(entry, dict):
                    continue
                item = dict(entry)
                if pname := item.pop("provider_name", None):
                    target = _resolve_model(str(pname), "Xử lý văn bản")
                    if target is not None:
                        item["provider_id"] = target.id
                        resolved_doc_models.append(item)
            if resolved_doc_models and not req.dry_run and defaults_row is not None:
                defaults_row.document_models = resolved_doc_models

        if not req.dry_run and defaults_row is not None:
            defaults_row.updated_by = actor_str

    if not req.dry_run:
        record_event(
            db,
            actor,
            "modelops.config_imported",
            fields=[
                f"mode:{req.mode}",
                f"connections:+{len(report.connections_created)}/~{len(report.connections_updated)}",
                f"models:+{len(report.models_created)}/~{len(report.models_updated)}",
                f"defaults:{len(report.defaults_applied)}",
            ],
        )
        await db.commit()

    return report
