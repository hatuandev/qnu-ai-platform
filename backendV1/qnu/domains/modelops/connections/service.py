"""Admin provider onboarding, independent from executable model/grant IDs."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.modelops.access import require_model_admin
from qnu.domains.modelops.audit import record_event
from qnu.domains.modelops.connections.schemas import (
    ConnectionCreate,
    ConnectionModelCreate,
    ConnectionResponse,
    ConnectionTestRequest,
    ConnectionTestResponse,
    ConnectionUpdate,
    ConnectionUsageResponse,
    KeyUsageStats,
    ModelUsageStats,
    QuotaCycleSummary,
    ResetCooldownResponse,
)
from qnu.domains.modelops.diagnostics.schemas import DiagnosticCheck
from qnu.domains.modelops.diagnostics.service import HISTORY_KEY, history_current
from qnu.domains.modelops.keys.scope import (
    SHARED_KEY_OWNER_KEY,
    credential_owner,
    shared_key_owner_id,
)
from qnu.domains.modelops.models import ModelOpsEvent, Provider, ProviderKey
from qnu.domains.modelops.providers.service import provider_service
from qnu.domains.modelops.resilience.quota import (
    clear_key_quota_exhaustion,
    evaluate_key_quota,
    read_cycle_usage,
)
from qnu.domains.modelops.resilience.service import effective_policy
from qnu.domains.modelops.schemas import ProviderCreateRequest
from qnu.domains.workspaces.access import actor_ref
from qnu.platform.errors import Conflict, EntityNotFound
from qnu.platform.network_policy import assert_allowed_endpoint
from qnu.ports.provider_diagnostics import ProviderDiagnosticClient

# Protocols stored as their own provider type; engine protocols map safely within DB constraint.
DIRECT_PROVIDER_TYPES = ("mineru", "mistral", "ollama", "llamacpp", "local")
_API_TYPE_TO_PROVIDER_TYPE = {
    "mineru": "mineru",
    "mistral": "mistral",
    "ollama": "ollama",
    "llamacpp": "llamacpp",
    "llama_cpp": "llamacpp",
    "llama-cpp": "llamacpp",
    "vllm": "local",
    "sglang": "local",
    "local": "local",
    "openai_compatible": "openai_compatible",
}
_CAP_ORDER = ("chat", "embedding", "rerank", "ocr")


def _resolve_provider_type(api_type: str | None) -> str:
    key = (api_type or "openai_compatible").strip().lower()
    return _API_TYPE_TO_PROVIDER_TYPE.get(key, "openai_compatible")


async def get_connection(db: AsyncSession, connection_id: str, *, lock: bool = False) -> Provider:
    stmt = select(Provider).where(Provider.id == connection_id, Provider.is_connection.is_(True))
    if lock:
        stmt = stmt.with_for_update()
    row = await db.scalar(stmt.execution_options(populate_existing=True))
    if row is None:
        raise EntityNotFound("Không tìm thấy nhà cung cấp.", code="connection_not_found")
    return row


async def output(db: AsyncSession, rows: list[Provider]) -> list[ConnectionResponse]:
    ids = [p.id for p in rows]
    models = (
        (await db.scalars(select(Provider).where(Provider.parent_id.in_(ids)))).all() if ids else []
    )
    shared_ids = {
        sid
        for p in rows
        if (sid := shared_key_owner_id(p)) and sid != p.id
    }
    shared_owners: dict[str, Provider] = {}
    if shared_ids:
        owner_rows = (
            await db.scalars(
                select(Provider).where(
                    Provider.id.in_(shared_ids),
                    Provider.is_connection.is_(True),
                )
            )
        ).all()
        shared_owners = {p.id: p for p in owner_rows}

    key_owner_by_row: dict[str, str] = {}
    shared_owner_name_by_row: dict[str, str | None] = {}
    shared_owner_id_by_row: dict[str, str | None] = {}
    for row in rows:
        sid = shared_key_owner_id(row)
        target = shared_owners.get(sid) if sid else None
        if (
            target is not None
            and target.id != row.id
            and target.provider_type == row.provider_type
            and target.base_url.rstrip("/") == row.base_url.rstrip("/")
        ):
            key_owner_by_row[row.id] = target.id
            shared_owner_id_by_row[row.id] = target.id
            shared_owner_name_by_row[row.id] = target.name
        else:
            key_owner_by_row[row.id] = row.id
            shared_owner_id_by_row[row.id] = None
            shared_owner_name_by_row[row.id] = None

    key_owner_ids = list(set(key_owner_by_row.values()))
    keys = (
        (
            await db.scalars(
                select(ProviderKey)
                .where(ProviderKey.provider_id.in_(key_owner_ids))
                .order_by(ProviderKey.priority, ProviderKey.created_at)
            )
        ).all()
        if key_owner_ids
        else []
    )
    result = []
    for row in rows:
        children = [m for m in models if m.parent_id == row.id]
        eff_owner_id = key_owner_by_row[row.id]
        owned = [k for k in keys if k.provider_id == eff_owner_id]
        active = [k for k in owned if k.status == "active"]
        history = (row.extra_config or {}).get(HISTORY_KEY, [])
        status, tested_at = "untested", None
        if history:
            latest = history[0]
            check = DiagnosticCheck.model_validate(latest)
            status = (
                "stale"
                if not history_current(row, latest, active)
                else ("success" if check.outcome == "ok" else check.outcome)
            )
            tested_at = check.tested_at
        extra = row.extra_config or {}
        raw_family = extra.get("connection_family", "custom")
        family = (
            raw_family
            if raw_family in {"openai", "gemini", "qnu", "custom", "anthropic"}
            else "custom"
        )
        prefix = extra.get("prefix")
        api_type = extra.get("api_type") or (
            "mineru"
            if row.provider_type == "mineru"
            else "mistral"
            if row.provider_type == "mistral"
            else "llama_cpp"
            if row.provider_type == "llamacpp"
            else "ollama"
            if row.provider_type == "ollama"
            else "anthropic"
            if family == "anthropic"
            else "openai_compatible"
        )
        cap_set = {cap for m in children for cap in (m.capabilities or [])}
        for cap in extra.get("default_capabilities") or []:
            cap_set.add(cap)
        if row.provider_type in ("mineru", "mistral") and not cap_set:
            cap_set.add("ocr")
        ordered_caps = [cap for cap in _CAP_ORDER if cap in cap_set]
        result.append(
            ConnectionResponse(
                id=row.id,
                name=row.name,
                family=family,
                provider_type=row.provider_type,
                base_url=row.base_url,
                timeout_seconds=row.timeout_seconds,
                is_active=row.is_active,
                prefix=prefix,
                api_type=api_type,
                capabilities=ordered_caps,
                model_count=len(children),
                active_model_count=sum(m.is_active for m in children),
                active_keys_count=len(active),
                total_keys_count=len(owned),
                shared_key_owner_id=shared_owner_id_by_row[row.id],
                shared_key_owner_name=shared_owner_name_by_row[row.id],
                last_probe_status=status,
                last_probe_at=tested_at,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
    return result


async def list_connections(db: AsyncSession) -> list[ConnectionResponse]:
    rows = (
        await db.scalars(
            select(Provider)
            .where(Provider.is_connection.is_(True))
            .order_by(Provider.created_at, Provider.id)
        )
    ).all()
    return await output(db, list(rows))


async def _find_primary_shared_key_owner(
    db: AsyncSession,
    *,
    provider_type: str,
    base_url: str,
    exclude_id: str,
) -> str | None:
    """Find an existing root connection for the same provider_type + endpoint to share keys with."""
    norm_url = base_url.rstrip("/")
    rows = (
        await db.scalars(
            select(Provider)
            .where(
                Provider.is_connection.is_(True),
                Provider.provider_type == provider_type,
                Provider.id != exclude_id,
            )
            .order_by(Provider.created_at, Provider.id)
        )
    ).all()
    candidates = [
        item
        for item in rows
        if item.base_url.rstrip("/") == norm_url and shared_key_owner_id(item) is None
    ]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0].id
    key_counts = {
        pid: count
        for pid, count in (
            await db.execute(
                select(ProviderKey.provider_id, func.count(ProviderKey.id))
                .where(
                    ProviderKey.provider_id.in_([item.id for item in candidates]),
                    ProviderKey.status == "active",
                )
                .group_by(ProviderKey.provider_id)
            )
        ).all()
    }
    candidates.sort(key=lambda item: (-key_counts.get(item.id, 0), item.created_at, item.id))
    return candidates[0].id


async def save_connection(
    db: AsyncSession,
    actor: AuthActor,
    req: ConnectionCreate | ConnectionUpdate,
    connection_id: str | None = None,
) -> ConnectionResponse:
    require_model_admin(actor)
    if req.base_url:
        assert_allowed_endpoint(req.base_url, allow_private=True)
    row = await get_connection(db, connection_id, lock=True) if connection_id else None
    if req.name is not None:
        duplicate = await db.scalar(select(Provider.id).where(Provider.name == req.name))
        if duplicate and (row is None or duplicate != row.id):
            raise Conflict("Tên nhà cung cấp đã tồn tại.", code="provider_name_exists")
    if (
        row is not None
        and req.base_url is not None
        and row.base_url.rstrip("/") != req.base_url.rstrip("/")
    ):
        child = await db.scalar(select(Provider.id).where(Provider.parent_id == row.id).limit(1))
        if child:
            raise Conflict(
                "Nhà cung cấp đã có model đang được tham chiếu; tạo kết nối mới khi đổi endpoint.",
                code="connection_endpoint_bound",
            )
    if row is None:
        if req.name is None or req.base_url is None:
            raise Conflict("Tên và địa chỉ API không được để trống.", code="invalid_input")
        row = Provider(
            id="conn_" + uuid.uuid4().hex[:16],
            is_connection=True,
            model_name="",
            capabilities=[],
            provider_type="openai_compatible",
            created_by=actor_ref(actor),
            extra_config={},
        )
        db.add(row)

    if req.name is not None:
        row.name = req.name
    if req.base_url is not None:
        row.base_url = req.base_url.rstrip("/")
    if req.timeout_seconds is not None:
        row.timeout_seconds = req.timeout_seconds

    current_extra = dict(row.extra_config or {})
    if req.api_type is not None:
        api_type = req.api_type.strip()
        target_type = _resolve_provider_type(api_type)
        if target_type != row.provider_type and connection_id:
            child = await db.scalar(
                select(Provider.id).where(Provider.parent_id == row.id).limit(1)
            )
            if child:
                raise Conflict(
                    "Kết nối đã có model; tạo kết nối mới khi đổi giao thức.",
                    code="connection_endpoint_bound",
                )
        row.provider_type = target_type
    if req.family is not None:
        current_extra["connection_family"] = req.family
    if req.prefix is not None:
        current_extra["prefix"] = req.prefix
    if req.api_type is not None:
        current_extra["api_type"] = req.api_type
    if req.capabilities is not None:
        current_extra["default_capabilities"] = list(dict.fromkeys(req.capabilities))
    if isinstance(req, ConnectionUpdate) and "shared_key_owner_id" in req.model_fields_set:
        raw_owner = (req.shared_key_owner_id or "").strip()
        if not raw_owner:
            current_extra.pop(SHARED_KEY_OWNER_KEY, None)
        else:
            if raw_owner == row.id:
                raise Conflict(
                    "Không thể tự liên kết kho khóa với chính kết nối này.",
                    code="shared_key_owner_invalid",
                )
            target = await get_connection(db, raw_owner)
            if shared_key_owner_id(target) is not None:
                raise Conflict(
                    "Kết nối đích cũng đang dùng chung khóa với nơi khác; hãy chọn kết nối giữ khóa gốc.",
                    code="shared_key_owner_chained",
                )
            if (
                target.provider_type != row.provider_type
                or target.base_url.rstrip("/") != row.base_url.rstrip("/")
            ):
                raise Conflict(
                    "Chỉ được dùng chung kho khóa giữa các kết nối cùng nhà cung cấp và cùng endpoint.",
                    code="shared_key_owner_incompatible",
                )
            dependents = (
                await db.scalars(select(Provider).where(Provider.is_connection.is_(True)))
            ).all()
            if any(
                dep.id != row.id and shared_key_owner_id(dep) == row.id
                for dep in dependents
            ):
                raise Conflict(
                    "Đang có kết nối khác dùng chung khóa từ kết nối này; hãy gỡ liên kết đó trước.",
                    code="shared_key_owner_has_dependents",
                )
            current_extra[SHARED_KEY_OWNER_KEY] = target.id
    elif connection_id is None:
        auto_owner_id = await _find_primary_shared_key_owner(
            db,
            provider_type=row.provider_type,
            base_url=row.base_url,
            exclude_id=row.id,
        )
        if auto_owner_id is not None:
            current_extra[SHARED_KEY_OWNER_KEY] = auto_owner_id
    row.extra_config = current_extra

    if isinstance(req, ConnectionUpdate) and req.is_active is not None:
        row.is_active = req.is_active
    elif connection_id is None:
        row.is_active = True

    record_event(
        db,
        actor,
        "connection.updated" if connection_id else "connection.created",
        row.id,
        ["name", "family", "base_url", "is_active", "prefix", "api_type"],
    )
    await db.commit()
    return (await output(db, [row]))[0]


async def _provider_references(db: AsyncSession, ids: set[str]) -> list[str]:
    from qnu.domains.assistants.models import Assistant
    from qnu.domains.knowledge.compilation.models import CompilationRun
    from qnu.domains.knowledge.compilation.review.models import CompilationReview
    from qnu.domains.knowledge.index.models import IndexRun
    from qnu.domains.modelops.models import (
        ModelDefaults,
        ModelUsageRecord,
    )

    default_columns = (
        ModelDefaults.chat_provider_id,
        ModelDefaults.embedding_provider_id,
        ModelDefaults.rerank_provider_id,
        ModelDefaults.ocr_provider_id,
        ModelDefaults.document_provider_id,
    )
    checks = (
        (
            "cấu hình mặc định hệ thống",
            select(ModelDefaults.id).where(
                or_(*(column.in_(ids) for column in default_columns))
            ),
        ),
        ("trợ lý", select(Assistant.id).where(Assistant.chat_provider_id.in_(ids))),
        ("lịch sử lập chỉ mục", select(IndexRun.id).where(IndexRun.provider_id.in_(ids))),
        (
            "lịch sử biên soạn",
            select(CompilationRun.id).where(CompilationRun.provider_id.in_(ids)),
        ),
        (
            "lịch sử phản biện",
            select(CompilationReview.id).where(CompilationReview.provider_id.in_(ids)),
        ),
        (
            "lịch sử sử dụng model",
            select(ModelUsageRecord.id).where(ModelUsageRecord.provider_id.in_(ids)),
        ),
    )
    references = [
        label
        for label, statement in checks
        if await db.scalar(statement.limit(1)) is not None
    ]
    defaults_row = await db.scalar(select(ModelDefaults).limit(1))
    if (
        defaults_row
        and isinstance(defaults_row.document_models, list)
        and any(
            isinstance(item, dict) and item.get("provider_id") in ids
            for item in defaults_row.document_models
        )
        and "cấu hình mặc định hệ thống" not in references
    ):
        references.append("cấu hình xử lý tài liệu")
    return references


async def _require_unreferenced(db: AsyncSession, ids: set[str]) -> None:
    references = await _provider_references(db, ids)
    if references:
        raise Conflict(
            "Không thể xóa model/nhà cung cấp đang được tham chiếu: "
            + ", ".join(references)
            + ". Hãy chuyển cấu hình, trợ lý và quyền sử dụng sang model khác trước.",
            code="model_provider_in_use",
        )


async def delete_connection(db: AsyncSession, actor: AuthActor, connection_id: str) -> None:
    require_model_admin(actor)
    row = await get_connection(db, connection_id, lock=True)
    all_conns = (
        await db.scalars(select(Provider).where(Provider.is_connection.is_(True)))
    ).all()
    dependents = [c.name for c in all_conns if c.id != connection_id and shared_key_owner_id(c) == connection_id]
    if dependents:
        raise Conflict(
            "Không thể xóa kết nối đang chia sẻ kho khóa cho: "
            + ", ".join(dependents)
            + ". Hãy gỡ liên kết dùng chung khóa trước.",
            code="shared_key_owner_in_use",
        )
    # Delete child models
    child_ids = list((await db.scalars(select(Provider.id).where(Provider.parent_id == connection_id))).all())
    await _require_unreferenced(db, {connection_id, *child_ids})
    for cid in child_ids:
        child = await db.get(Provider, cid)
        if child:
            await db.delete(child)
    # Delete keys
    keys = list((await db.scalars(select(ProviderKey).where(ProviderKey.provider_id == connection_id))).all())
    for k in keys:
        await db.delete(k)
    # Delete connection itself
    await db.delete(row)
    record_event(db, actor, "connection.deleted", connection_id, ["deleted"])
    await db.commit()


async def _shared_key_id(db: AsyncSession, connection_id: str) -> str | None:
    owner = await credential_owner(db, connection_id)
    return await db.scalar(
        select(ProviderKey.id)
        .where(
            ProviderKey.provider_id == owner.id,
            ProviderKey.status == "active",
            ProviderKey.model_ids.is_(None),
        )
        .order_by(ProviderKey.priority, ProviderKey.created_at, ProviderKey.id)
        .limit(1)
    )


def _normalize_model_name(base_url: str, model_name: str) -> str:
    cleaned = model_name.strip()
    if "generativelanguage.googleapis.com" in base_url.lower() and cleaned.startswith("models/"):
        stripped = cleaned.removeprefix("models/")
        if stripped:
            return stripped
    return cleaned


async def add_model(
    db: AsyncSession,
    actor: AuthActor,
    connection_id: str,
    req: ConnectionModelCreate,
    *,
    client: ProviderDiagnosticClient | None = None,
) -> Provider:
    require_model_admin(actor)
    if (
        client is not None
        and req.discovery_check_id is None
        and req.token_limits is None
        and req.embedding_dimension is None
    ):
        from qnu.domains.modelops.connections.capacity import cached_metadata

        parent = await get_connection(db, connection_id)
        normalized_hint = _normalize_model_name(parent.base_url, req.model_name)
        if (
            parent.is_active
            and parent.provider_type != "mineru"
            and (key_id := await _shared_key_id(db, connection_id)) is not None
            and not await cached_metadata(db, actor, parent, normalized_hint)
        ):
            await test_connection(
                db, actor, connection_id, ConnectionTestRequest(key_id=key_id), client
            )
    parent = await get_connection(db, connection_id, lock=True)
    if not parent.is_active:
        raise Conflict("Nhà cung cấp đang tắt.", code="provider_inactive")
    model_name = _normalize_model_name(parent.base_url, req.model_name)
    existing = await db.scalar(
        select(Provider.id).where(
            Provider.parent_id == connection_id, Provider.model_name == model_name
        )
    )
    if existing:
        raise Conflict("Model đã được thêm vào nhà cung cấp.", code="model_already_registered")
    if await _shared_key_id(db, parent.id) is None:
        raise Conflict(
            "Thêm API key dùng chung tại nhà cung cấp trước khi thêm model; khóa cũ giữ phạm vi model ban đầu.",
            code="connection_key_required",
        )
    limits, dimension, basis, source = (
        req.token_limits,
        req.embedding_dimension,
        "operator_configured",
        None,
    )
    if parent.provider_type != "mineru" and (
        req.discovery_check_id or (limits is None and dimension is None)
    ):
        from qnu.domains.modelops.connections.capacity import (
            cached_metadata,
            current_discovery,
            merge_limits,
            metadata_for,
            source_for,
        )

        cached = None
        if req.discovery_check_id:
            check = await current_discovery(db, actor, parent, req.discovery_check_id)
            cached = check, metadata_for(check, model_name)
        else:
            cached = await cached_metadata(db, actor, parent, model_name)
        if cached:
            check, metadata = cached
            limits = merge_limits(None, metadata)
            dimension = metadata.embedding_dimension if "embedding" in req.capabilities else None
            basis, source = "server_reported", source_for(check, metadata)
    parent_api_type = (parent.extra_config or {}).get("api_type")
    child_provider_type = (
        parent.provider_type
        if parent.provider_type in DIRECT_PROVIDER_TYPES
        else _resolve_provider_type(str(parent_api_type) if parent_api_type else None)
    )
    # ProviderCreateRequest applies existing capability/capacity validations.
    model = await provider_service.create(
        db,
        ProviderCreateRequest(
            name=f"{parent.name} · {model_name}",
            base_url=parent.base_url,
            provider_type=child_provider_type,
            model_name=model_name,
            display_name=req.display_name or None,
            capabilities=req.capabilities,
            timeout_seconds=parent.timeout_seconds,
            token_limits=limits,
            embedding_dimension=dimension,
        ),
        actor,
        parent_id=parent.id,
        capacity_basis=basis,
        capacity_source=source,
    )
    if parent_api_type:
        model.extra_config = {**(model.extra_config or {}), "api_type": parent_api_type}
        await db.commit()
        await db.refresh(model)
    return model


async def delete_model(
    db: AsyncSession, actor: AuthActor, connection_id: str, model_id: str
) -> None:
    require_model_admin(actor)
    await get_connection(db, connection_id, lock=True)
    model = (await db.scalars(
        select(Provider).where(Provider.id == model_id, Provider.parent_id == connection_id)
    )).first()
    if model is None:
        raise EntityNotFound("Không tìm thấy model trong nhà cung cấp này.", code="model_not_found")
    await _require_unreferenced(db, {model.id})
    await db.delete(model)
    record_event(db, actor, "model.deleted", model_id, ["deleted"])
    await db.commit()


async def delete_key(
    db: AsyncSession, actor: AuthActor, connection_id: str, key_id: str
) -> None:
    require_model_admin(actor)
    owner = await credential_owner(db, connection_id, lock=True)
    key = (await db.scalars(
        select(ProviderKey).where(ProviderKey.id == key_id, ProviderKey.provider_id == owner.id)
    )).first()
    if key is None:
        raise EntityNotFound("Không tìm thấy API key.", code="key_not_found")
    await db.delete(key)
    record_event(db, actor, "key.deleted", key_id, ["deleted"])
    await db.commit()


async def list_models(db: AsyncSession, connection_id: str):
    await get_connection(db, connection_id)
    return list(
        (
            await db.scalars(
                select(Provider).where(Provider.parent_id == connection_id).order_by(Provider.name)
            )
        ).all()
    )


async def test_connection(
    db: AsyncSession,
    actor: AuthActor,
    connection_id: str,
    req: ConnectionTestRequest,
    client: ProviderDiagnosticClient | None = None,
) -> ConnectionTestResponse:
    from qnu.adapters.providers.diagnostics import HttpProviderDiagnosticClient
    from qnu.domains.modelops.connections.testing import run_test

    require_model_admin(actor)
    parent = await get_connection(db, connection_id)
    return await run_test(db, actor, parent, req, client or HttpProviderDiagnosticClient())


async def connection_usage(
    db: AsyncSession,
    connection_id: str,
    *,
    days: int | None = None,
    scope: Literal["connection", "pool"] = "connection",
) -> ConnectionUsageResponse:
    """Aggregate real runtime execution stats per connection (or shared pool), model, and API key."""
    conn = await get_connection(db, connection_id)
    owner = await credential_owner(db, connection_id)
    all_conns = (
        await db.scalars(select(Provider).where(Provider.is_connection.is_(True)))
    ).all()
    pool_conn_ids = [
        row.id
        for row in all_conns
        if row.id == owner.id or shared_key_owner_id(row) == owner.id
    ]
    shared_connection_count = max(1, len(pool_conn_ids))
    scoped_conn_ids = pool_conn_ids if scope == "pool" else [connection_id]

    child_rows = list(
        (
            await db.execute(
                select(Provider.id, Provider.model_name).where(
                    Provider.parent_id.in_(scoped_conn_ids)
                )
            )
        ).all()
    )
    target_ids = [*scoped_conn_ids, *(row[0] for row in child_rows)]
    model_name_by_pid = {row[0]: row[1] for row in child_rows}

    stmt = select(
        ModelOpsEvent.provider_id,
        ModelOpsEvent.detail,
        ModelOpsEvent.created_at,
    ).where(
        ModelOpsEvent.action == "provider.execution",
        ModelOpsEvent.provider_id.in_(target_ids),
    )
    if days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        stmt = stmt.where(ModelOpsEvent.created_at >= cutoff)

    events = (await db.execute(stmt)).all()

    total_requests = 0
    success_requests = 0
    error_requests = 0
    rate_limited_requests = 0
    total_tokens = 0
    latency_sum = 0
    latency_count = 0
    last_used_at: datetime | None = None

    key_acc: dict[str, dict] = {}
    model_acc: dict[tuple[str, str], dict] = {}

    for prov_id, detail, created_at in events:
        if not isinstance(detail, dict):
            continue
        code = str(detail.get("code") or "")
        is_ok = code == "ok"
        upstream_status = detail.get("upstream_status")
        is_rate_limited = upstream_status == 429 or "rate_limited" in code
        raw_tokens = detail.get("total_tokens")
        tokens = int(raw_tokens) if isinstance(raw_tokens, int) and raw_tokens > 0 else 0
        raw_latency = detail.get("latency_ms")
        latency = int(raw_latency) if isinstance(raw_latency, (int, float)) and raw_latency >= 0 else None

        total_requests += 1
        if is_ok:
            success_requests += 1
        else:
            error_requests += 1
        if is_rate_limited:
            rate_limited_requests += 1
        total_tokens += tokens
        if latency is not None:
            latency_sum += latency
            latency_count += 1
        if created_at is not None and (last_used_at is None or created_at > last_used_at):
            last_used_at = created_at

        key_id = detail.get("key_id")
        if isinstance(key_id, str) and key_id:
            entry = key_acc.setdefault(
                key_id,
                {
                    "request_count": 0,
                    "success_count": 0,
                    "error_count": 0,
                    "rate_limited_count": 0,
                    "total_tokens": 0,
                    "latency_sum": 0,
                    "latency_count": 0,
                    "last_used_at": None,
                },
            )
            entry["request_count"] += 1
            entry["success_count"] += 1 if is_ok else 0
            entry["error_count"] += 0 if is_ok else 1
            entry["rate_limited_count"] += 1 if is_rate_limited else 0
            entry["total_tokens"] += tokens
            if latency is not None:
                entry["latency_sum"] += latency
                entry["latency_count"] += 1
            if created_at is not None and (
                entry["last_used_at"] is None or created_at > entry["last_used_at"]
            ):
                entry["last_used_at"] = created_at

        model_name = str(detail.get("model_name") or model_name_by_pid.get(prov_id) or "")
        if prov_id and model_name:
            m_entry = model_acc.setdefault(
                (prov_id, model_name),
                {
                    "request_count": 0,
                    "success_count": 0,
                    "error_count": 0,
                    "rate_limited_count": 0,
                    "total_tokens": 0,
                    "latency_sum": 0,
                    "latency_count": 0,
                    "last_used_at": None,
                },
            )
            m_entry["request_count"] += 1
            m_entry["success_count"] += 1 if is_ok else 0
            m_entry["error_count"] += 0 if is_ok else 1
            m_entry["rate_limited_count"] += 1 if is_rate_limited else 0
            m_entry["total_tokens"] += tokens
            if latency is not None:
                m_entry["latency_sum"] += latency
                m_entry["latency_count"] += 1
            if created_at is not None and (
                m_entry["last_used_at"] is None or created_at > m_entry["last_used_at"]
            ):
                m_entry["last_used_at"] = created_at

    now = datetime.now(UTC)
    policy = effective_policy(conn, owner)
    cycle_start, next_reset_at, cycle_map = read_cycle_usage(
        owner, policy.daily_reset_schedule, now
    )
    owner_keys = list(
        (
            await db.execute(
                select(ProviderKey.id, ProviderKey.cooldown_until).where(
                    ProviderKey.provider_id == owner.id
                )
            )
        ).all()
    )
    cooldown_by_key = {row[0]: row[1] for row in owner_keys}
    all_key_ids = list(dict.fromkeys([*key_acc.keys(), *cooldown_by_key.keys(), *cycle_map.keys()]))

    by_key = []
    for kid in all_key_ids:
        st = key_acc.get(kid)
        quota = evaluate_key_quota(
            cycle_map.get(kid),
            policy,
            cooldown_until=cooldown_by_key.get(kid),
            now=now,
        )
        if st is None and quota["cycle_requests"] == 0 and quota["quota_state"] == "ok":
            continue
        by_key.append(
            KeyUsageStats(
                key_id=kid,
                request_count=st["request_count"] if st else 0,
                success_count=st["success_count"] if st else 0,
                error_count=st["error_count"] if st else 0,
                rate_limited_count=st["rate_limited_count"] if st else 0,
                total_tokens=st["total_tokens"] if st else 0,
                avg_latency_ms=(
                    round(st["latency_sum"] / st["latency_count"])
                    if st and st["latency_count"] > 0
                    else None
                ),
                last_used_at=st["last_used_at"] if st else None,
                cycle_requests=quota["cycle_requests"],
                cycle_tokens=quota["cycle_tokens"],
                quota_percent=quota["quota_percent"],
                quota_state=quota["quota_state"],
                exhausted_reason=quota["exhausted_reason"],
            )
        )
    by_key.sort(key=lambda item: (-item.request_count, -item.total_tokens, item.key_id))
    by_model = [
        ModelUsageStats(
            provider_id=pid,
            model_name=mname,
            request_count=st["request_count"],
            success_count=st["success_count"],
            error_count=st["error_count"],
            rate_limited_count=st["rate_limited_count"],
            total_tokens=st["total_tokens"],
            avg_latency_ms=(
                round(st["latency_sum"] / st["latency_count"]) if st["latency_count"] > 0 else None
            ),
            last_used_at=st["last_used_at"],
        )
        for (pid, mname), st in sorted(
            model_acc.items(),
            key=lambda item: (-item[1]["request_count"], -item[1]["total_tokens"], item[0][1]),
        )
    ]
    quota_cycle = QuotaCycleSummary(
        reset_schedule=policy.daily_reset_schedule,
        cycle_start=cycle_start,
        next_reset_at=next_reset_at,
        daily_token_limit=policy.daily_token_limit,
        daily_request_limit=policy.daily_request_limit,
        warning_threshold_percent=policy.warning_threshold_percent,
        daily_exhausted_after_429s=policy.daily_exhausted_after_429s,
    )
    return ConnectionUsageResponse(
        connection_id=connection_id,
        days=days,
        scope=scope,
        shared_connection_count=shared_connection_count,
        total_requests=total_requests,
        success_requests=success_requests,
        error_requests=error_requests,
        rate_limited_requests=rate_limited_requests,
        total_tokens=total_tokens,
        avg_latency_ms=round(latency_sum / latency_count) if latency_count > 0 else None,
        last_used_at=last_used_at,
        quota_cycle=quota_cycle,
        by_key=by_key,
        by_model=by_model,
    )


async def reset_key_cooldown(
    db: AsyncSession,
    actor: AuthActor,
    connection_id: str,
    key_id: str | None = None,
) -> ResetCooldownResponse:
    """Manually release cooldown/daily-quota pause on one key or all keys of the effective owner."""
    require_model_admin(actor)
    await get_connection(db, connection_id)
    owner = await credential_owner(db, connection_id, lock=True)
    stmt = select(ProviderKey).where(ProviderKey.provider_id == owner.id)
    if key_id is not None:
        stmt = stmt.where(ProviderKey.id == key_id)
    keys = list((await db.scalars(stmt.with_for_update())).all())
    if key_id is not None and not keys:
        raise EntityNotFound(
            "Không tìm thấy khóa trong nhà cung cấp này.", code="provider_key_not_found"
        )
    reset_count = 0
    for key in keys:
        if key.cooldown_until is not None or key.consecutive_failures > 0:
            key.cooldown_until = None
            key.consecutive_failures = 0
            reset_count += 1
    clear_key_quota_exhaustion(owner, key_id)
    record_event(
        db,
        actor,
        "connection.key_cooldown_reset",
        owner.id,
        {"connection_id": connection_id, "key_id": key_id, "reset_count": reset_count},
    )
    await db.commit()
    return ResetCooldownResponse(connection_id=connection_id, reset_count=reset_count)
