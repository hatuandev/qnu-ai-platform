import json
import re
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.answer_review.models import AnswerReview
from qnu.domains.assistants.models import Assistant, AssistantCollection
from qnu.domains.assistants.schemas import (
    AssistantCollectionReadiness,
    AssistantConfig,
    AssistantRagPolicy,
    AssistantReadiness,
    AssistantUpdate,
    PersonaCraftRequest,
    PersonaCraftResponse,
)
from qnu.domains.conversations.models import Conversation, ConversationTurn
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.knowledge.index.models import IndexInput, IndexRun, IndexSync
from qnu.domains.knowledge.index.snapshots import (
    current_snapshot,
    publication_identity,
    published_identities_db,
)
from qnu.domains.knowledge.policies.access import load_collection
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.lifecycle.effects import cancel_related_jobs
from qnu.domains.lifecycle.guards import require_available, visible
from qnu.domains.lifecycle.models import ResourceState
from qnu.domains.lifecycle.purge_graph import _chunked
from qnu.domains.modelops.inference.service import prepare_chat_request
from qnu.domains.modelops.public_api import assert_provider_allowed
from qnu.domains.ocr.ids import new_id
from qnu.domains.workspaces.access import actor_ref, resolve_workspace_access
from qnu.domains.workspaces.public_api import record_workspace_event
from qnu.platform.errors import AppException, Conflict, EntityNotFound
from qnu.ports.blob_store import BlobStore
from qnu.ports.chat_model import ChatMessage, ChatModel


async def collection_bindings(
    db: AsyncSession, workspace_id: str, assistant_ids: list[str]
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    if not assistant_ids:
        return grouped
    rows = (
        await db.execute(
            select(AssistantCollection.assistant_id, AssistantCollection.collection_id)
            .where(
                AssistantCollection.workspace_id == workspace_id,
                AssistantCollection.assistant_id.in_(assistant_ids),
            )
            .order_by(AssistantCollection.position)
        )
    ).all()
    for assistant_id, collection_id in rows:
        grouped.setdefault(assistant_id, []).append(collection_id)
    return grouped


async def _attach_bindings(
    db: AsyncSession, workspace_id: str, rows: list[Assistant]
) -> list[Assistant]:
    grouped = await collection_bindings(db, workspace_id, [row.id for row in rows])
    for row in rows:
        bound = grouped.get(row.id)
        row.collection_ids = (
            bound if bound is not None else ([row.collection_id] if row.collection_id else [])
        )
    return rows


async def _replace_bindings(
    db: AsyncSession,
    row: Assistant,
    workspace_id: str,
    collection_ids: list[str],
    stored_ids: list[str],
) -> None:
    if collection_ids == stored_ids:
        return
    existing = {
        item.collection_id: item
        for item in (
            await db.scalars(
                select(AssistantCollection).where(
                    AssistantCollection.workspace_id == workspace_id,
                    AssistantCollection.assistant_id == row.id,
                )
            )
        ).all()
    }
    for collection_id, item in existing.items():
        if collection_id not in collection_ids:
            await db.delete(item)
    for position, collection_id in enumerate(collection_ids):
        item = existing.get(collection_id)
        if item is None:
            db.add(
                AssistantCollection(
                    assistant_id=row.id,
                    workspace_id=workspace_id,
                    collection_id=collection_id,
                    position=position,
                )
            )
        else:
            item.position = position


async def get_assistant(
    db: AsyncSession, actor: AuthActor, workspace_id: str, assistant_id: str, *, write: bool = False
) -> Assistant:
    await resolve_workspace_access(
        db, actor, workspace_id, required_roles=("admin",) if write else None, for_update=write
    )
    row = await db.scalar(
        select(Assistant)
        .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise EntityNotFound("Không tìm thấy trợ lý.", code="assistant_not_found")
    await require_available(db, workspace_id, "assistant", assistant_id)
    if row.collection_id:
        await load_collection(db, workspace_id, row.collection_id)
    await _attach_bindings(db, workspace_id, [row])
    return row


def _usable_binding():
    state = (
        select(ResourceState.resource_id)
        .where(
            ResourceState.kind == "collection",
            ResourceState.resource_id == AssistantCollection.collection_id,
            ResourceState.status != "active",
        )
        .correlate(AssistantCollection)
        .exists()
    )
    usable = (
        select(AssistantCollection.collection_id)
        .where(AssistantCollection.assistant_id == Assistant.id, ~state)
        .correlate(Assistant)
        .exists()
    )
    bound = (
        select(AssistantCollection.collection_id)
        .where(AssistantCollection.assistant_id == Assistant.id)
        .correlate(Assistant)
        .exists()
    )
    # An assistant saved before any collection is attached stays listed; it is
    # hidden only when every binding it has is unavailable.
    return or_(~bound, usable)


async def list_assistants(
    db: AsyncSession, actor: AuthActor, workspace_id: str, limit: int, offset: int
) -> list[Assistant]:
    await resolve_workspace_access(db, actor, workspace_id)
    rows = list(
        (
            await db.scalars(
                select(Assistant)
                .where(Assistant.workspace_id == workspace_id)
                .where(
                    visible("assistant", Assistant.id),
                    _usable_binding(),
                )
                .order_by(Assistant.created_at, Assistant.id)
                .offset(offset)
                .limit(limit)
            )
        ).all()
    )
    return await _attach_bindings(db, workspace_id, rows)


async def save_assistant(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    req: AssistantConfig,
    assistant_id: str | None = None,
) -> Assistant:
    await resolve_workspace_access(
        db, actor, workspace_id, required_roles=("admin",), for_update=True
    )
    if "collection_ids" in req.model_fields_set:
        # An explicit empty list unbinds every collection; the assistant still
        # saves but cannot serve turns until one is attached again.
        collection_ids = list(getattr(req, "collection_ids", None) or [])
    elif req.collection_id:
        collection_ids = [req.collection_id]
    else:
        collection_ids = []
    for collection_id in collection_ids:
        await load_collection(db, workspace_id, collection_id)
    # The scalar column mirrors the first binding so older readers keep working.
    req = req.model_copy(
        update={"collection_id": collection_ids[0] if collection_ids else None}
    )
    if assistant_id:
        existing = await get_assistant(db, actor, workspace_id, assistant_id, write=True)
        if "max_output_tokens" not in req.model_fields_set:
            req = req.model_copy(update={"max_output_tokens": existing.max_output_tokens})
        if "rag_policy" in req.model_fields_set:
            stored = AssistantRagPolicy.model_validate(existing.rag_policy)
            preserved: dict[str, object] = {}
            if "guardrail_policy" not in req.rag_policy.model_fields_set:
                # Older FE clients cannot accidentally reset a guardrail they do not expose.
                preserved["guardrail_policy"] = stored.guardrail_policy
            if "visible_chat_provider_ids" not in req.rag_policy.model_fields_set:
                preserved["visible_chat_provider_ids"] = stored.visible_chat_provider_ids
            if "fallback_chat_provider_ids" not in req.rag_policy.model_fields_set:
                preserved["fallback_chat_provider_ids"] = stored.fallback_chat_provider_ids
            if preserved:
                req = req.model_copy(
                    update={"rag_policy": req.rag_policy.model_copy(update=preserved)}
                )
        if "rag_policy" not in req.model_fields_set:
            # Older FE clients cannot accidentally reset a policy they do not expose.
            try:
                req = type(req).model_validate(
                    {**req.model_dump(mode="json"), "rag_policy": existing.rag_policy}
                )
            except ValidationError as exc:
                raise AppException(
                    "Ngân sách mới không tương thích RAG policy đang lưu; cần cập nhật policy cùng lúc.",
                    code="assistant_rag_policy_invalid",
                    status_code=422,
                ) from exc
    await assert_provider_allowed(db, actor, workspace_id, "chat", req.chat_provider_id)
    for visible_pid in req.rag_policy.visible_chat_provider_ids or []:
        await assert_provider_allowed(db, actor, workspace_id, "chat", visible_pid)
    for fallback_pid in req.rag_policy.fallback_chat_provider_ids or []:
        await assert_provider_allowed(db, actor, workspace_id, "chat", fallback_pid)
    if req.rag_policy.retrieval_mode == "hybrid_rerank":
        try:
            await assert_provider_allowed(
                db, actor, workspace_id, "rerank", req.rag_policy.rerank_provider_id
            )
        except Conflict as exc:
            # No rerank model configured: retrieval degrades to hybrid with a
            # trace at query time; a pinned or ungranted provider still fails.
            if exc.code != "model_not_configured":
                raise
    if req.rag_policy.verification_mode != "off":
        await assert_provider_allowed(
            db,
            actor,
            workspace_id,
            "chat",
            req.rag_policy.verification_provider_id or req.chat_provider_id,
        )
    cancelled_turns = 0
    previous_collection_id: str | None = None
    previous_collection_ids: list[str] | None = None
    stored_ids: list[str] = []
    if assistant_id:
        row = await get_assistant(db, actor, workspace_id, assistant_id, write=True)
        if not isinstance(req, AssistantUpdate) or row.revision != req.expected_revision:
            raise Conflict("Cấu hình trợ lý đã thay đổi.", code="assistant_revision_conflict")
        stored_ids = row.collection_ids
        if collection_ids != stored_ids:
            previous_collection_ids = stored_ids
        if (collection_ids[0] if collection_ids else None) != row.collection_id:
            previous_collection_id = row.collection_id
        if not req.is_active:
            cancelled_turns = await cancel_related_jobs(db, workspace_id, "assistant", row)
        # Pausing and resuming the same configuration must not strand its conversations.
        if collection_ids != stored_ids or any(
            (
                AssistantRagPolicy.model_validate(row.rag_policy).model_dump(mode="json")
                if key == "rag_policy"
                else getattr(row, key)
            )
            != value
            for key, value in req.model_dump(
                mode="json", exclude={"expected_revision", "is_active", "collection_ids"}
            ).items()
        ):
            row.revision += 1
    else:
        row = Assistant(
            id=new_id("ast"), workspace_id=workspace_id, created_by=actor_ref(actor), revision=1
        )
        db.add(row)
    for key, value in req.model_dump(
        mode="json", exclude={"expected_revision", "collection_ids"}
    ).items():
        setattr(row, key, value)
    await _replace_bindings(db, row, workspace_id, collection_ids, stored_ids)
    row.updated_at = utcnow()
    await record_workspace_event(
        db,
        workspace_id=workspace_id,
        actor=actor,
        action="assistant.updated" if assistant_id else "assistant.created",
        detail={
            "assistant_id": row.id,
            "revision": row.revision,
            "collection_id": row.collection_id,
            "collection_ids": collection_ids,
            "previous_collection_id": previous_collection_id,
            "previous_collection_ids": previous_collection_ids,
            "provider_id": row.chat_provider_id,
            "cancelled_turns": cancelled_turns,
        },
    )
    await db.commit()
    await db.refresh(row)
    await _attach_bindings(db, workspace_id, [row])
    return row


async def delete_assistant(
    db: AsyncSession, actor: AuthActor, workspace_id: str, assistant_id: str
) -> dict[str, int]:
    """Permanently removes an assistant, including its trash state and dependent chats.

    Collection purge checks every ``chat_assistants`` row, so a soft-deleted row would
    keep the collection locked forever; this is the only path that frees it. Chat turns,
    conversations and answer reviews reference the assistant with RESTRICT, so they are
    deleted in dependency order inside the same transaction.
    """
    await resolve_workspace_access(
        db, actor, workspace_id, required_roles=("admin",), for_update=True
    )
    row = await db.scalar(
        select(Assistant)
        .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise EntityNotFound("Không tìm thấy trợ lý.", code="assistant_not_found")
    cancelled_turns = await cancel_related_jobs(db, workspace_id, "assistant", row)
    conversation_ids = list(
        (
            await db.scalars(
                select(Conversation.id).where(
                    Conversation.workspace_id == workspace_id,
                    Conversation.assistant_id == assistant_id,
                )
            )
        ).all()
    )
    turns_deleted = 0
    for batch_ids in _chunked(conversation_ids):
        turns_deleted += (
            await db.execute(
                delete(ConversationTurn).where(
                    ConversationTurn.workspace_id == workspace_id,
                    ConversationTurn.conversation_id.in_(batch_ids),
                )
            )
        ).rowcount
    reviews_deleted = (
        await db.execute(
            delete(AnswerReview).where(
                AnswerReview.workspace_id == workspace_id,
                AnswerReview.assistant_id == assistant_id,
            )
        )
    ).rowcount
    conversations_deleted = (
        await db.execute(
            delete(Conversation).where(
                Conversation.workspace_id == workspace_id,
                Conversation.assistant_id == assistant_id,
            )
        )
    ).rowcount
    # Lifecycle rows carry no foreign key; remove them explicitly so a restore
    # cannot resurrect a state for an identifier that no longer exists.
    for batch_ids in _chunked(conversation_ids):
        await db.execute(
            delete(ResourceState).where(
                ResourceState.workspace_id == workspace_id,
                ResourceState.kind == "conversation",
                ResourceState.resource_id.in_(batch_ids),
            )
        )
    await db.execute(
        delete(ResourceState).where(
            ResourceState.workspace_id == workspace_id,
            ResourceState.kind == "assistant",
            ResourceState.resource_id == assistant_id,
        )
    )
    await db.delete(row)
    await record_workspace_event(
        db,
        workspace_id=workspace_id,
        actor=actor,
        action="assistant.deleted",
        detail={
            "assistant_id": assistant_id,
            "revision": row.revision,
            "collection_id": row.collection_id,
            "cancelled_turns": cancelled_turns,
            "conversations_deleted": conversations_deleted,
            "turns_deleted": turns_deleted,
            "answer_reviews_deleted": reviews_deleted,
        },
    )
    await db.commit()
    return {
        "conversations_deleted": conversations_deleted,
        "turns_deleted": turns_deleted,
        "answer_reviews_deleted": reviews_deleted,
        "cancelled_turns": cancelled_turns,
    }


async def _collection_readiness(
    db: AsyncSession, blob: BlobStore, actor: AuthActor, workspace_id: str, collection_id: str
) -> AssistantCollectionReadiness:
    collection = await load_collection(db, workspace_id, collection_id)
    verified_by_doc, needs_full = await published_identities_db(db, workspace_id, collection_id)
    identities: list[dict] = []
    if not needs_full:
        identities = [verified_by_doc[doc_id] for doc_id in sorted(verified_by_doc)]
    else:
        try:
            published = await current_snapshot(db, blob, actor, workspace_id, collection_id)
            identities = [publication_identity(item) for item in published]
        except AppException as exc:
            if exc.code != "index_no_published_documents":
                raise
    active = await db.scalar(
        select(IndexRun).where(
            IndexRun.workspace_id == workspace_id,
            IndexRun.collection_id == collection_id,
            IndexRun.is_active.is_(True),
            IndexRun.status == "completed",
        )
    )
    served = 0
    matches = False
    if active is not None and identities:
        bindings = {
            tuple(row)
            for row in (
                await db.execute(
                    select(
                        IndexInput.document_id,
                        IndexInput.version_id,
                        IndexInput.publication_decision_id,
                        IndexInput.bundle_sha256,
                        IndexInput.version_state,
                    ).where(IndexInput.run_id == active.id)
                )
            ).all()
        }
        served = sum(
            1
            for item in identities
            if (
                item["document_id"],
                item["version_id"],
                item["publication_decision_id"],
                item["bundle_sha256"],
                item["version_state"],
            )
            in bindings
        )
        matches = active.input_sha256 == digest(identities)
    sync = await db.get(IndexSync, collection_id)
    sync_status = sync.status if sync is not None else "not_requested"
    sync_error = sync.error_code if sync is not None else None
    published_count = len(identities)

    if published_count == 0:
        status = "empty"
    elif active is not None and matches:
        # The active generation already carries the exact current publication;
        # a lagging outbox row cannot make that content stale.
        status = "ready"
    elif sync_status in {"pending", "building"}:
        status = "syncing"
    elif sync_status in {"failed", "uncertain"}:
        status = sync_status
    elif active is None:
        status = "not_indexed"
    else:
        status = "outdated"

    return AssistantCollectionReadiness(
        collection_id=collection_id,
        collection_name=collection.name,
        status=status,
        published_document_count=published_count,
        served_document_count=served,
        index_run_id=active.id if active is not None else None,
        index_generation=active.generation if active is not None else None,
        sync_status=sync_status,
        sync_error_code=sync_error,
    )


async def assistant_readiness(
    db: AsyncSession,
    blob: BlobStore,
    actor: AuthActor,
    workspace_id: str,
    assistant_id: str,
) -> AssistantReadiness:
    assistant = await get_assistant(db, actor, workspace_id, assistant_id)
    if not assistant.collection_ids:
        return AssistantReadiness(
            assistant_id=assistant.id,
            status="ready",
            published_document_count=0,
            served_document_count=0,
            sync_status="not_applicable",
            collections=[],
            checked_at=datetime.now(UTC),
        )
    entries = [
        await _collection_readiness(db, blob, actor, workspace_id, collection_id)
        for collection_id in assistant.collection_ids
    ]
    first = entries[0]
    return AssistantReadiness(
        assistant_id=assistant.id,
        collection_id=first.collection_id,
        collection_name=first.collection_name,
        status=first.status,
        published_document_count=first.published_document_count,
        served_document_count=first.served_document_count,
        index_run_id=first.index_run_id,
        index_generation=first.index_generation,
        sync_status=first.sync_status,
        sync_error_code=first.sync_error_code,
        collections=entries,
        checked_at=datetime.now(UTC),
    )


def _parse_persona_craft_json(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
        raise AppException(
            "Mô hình AI không trả về cấu trúc JSON hợp lệ khi soạn persona.",
            code="persona_craft_invalid",
            status_code=502,
        )


_DOMAIN_PRESET_GUIDANCE: dict[str, tuple[str, str]] = {
    "admission": (
        "Tuyển sinh Đại học Quy Nhơn",
        (
            "- Luôn nêu rõ năm tuyển sinh, mã ngành/mã xét tuyển, phương thức xét tuyển (PT1/PT2/PT3/PT4) và khóa học; không gộp chương trình đại trà với chương trình giảng dạy bằng tiếng Anh.\n"
            "- Tách bạch điểm sàn (ngưỡng đầu vào) và điểm chuẩn lịch sử; không cam kết trúng tuyển; không tự thay dấu '–' bằng 0.\n"
            "- Tổ hợp xét tuyển: ghi rõ mã tổ hợp kèm tên môn đúng theo danh mục ngành và bảng quy đổi trong kho; không tự tạo mã.\n"
            "- Học phí: phân biệt đơn giá/tín chỉ, học kỳ I tạm thu và toàn khóa tạm tính theo đúng khóa; không dùng K49 suy cho K50.\n"
            "- Quy đổi ngoại ngữ (IELTS/VSTEP) và hỗ trợ sư phạm (NĐ 116): nêu đủ phương thức được áp dụng, điều kiện hiệu lực và thủ tục nộp minh chứng theo văn bản."
        ),
    ),
    "academic": (
        "Đào tạo & Học vụ",
        (
            "- Xác định rõ bậc học, hình thức đào tạo, khóa, ngành/chương trình và phiên bản quy chế trước khi trả lời về tín chỉ, tiên quyết, chuẩn đầu ra, học lại/cải thiện hoặc xét tốt nghiệp.\n"
            "- Phân biệt quy chế chung, quy định nội bộ, kế hoạch học kỳ và thông báo điều chỉnh; không lấy quy định tuyển sinh suy ra quy chế đào tạo.\n"
            "- Không đoán kết quả học tập cá nhân, không cam kết đủ điều kiện tốt nghiệp và không tiết lộ dữ liệu học vụ của người khác khi chưa xác thực quyền."
        ),
    ),
    "administration": (
        "Hành chính & Quy chế nội bộ",
        (
            "- Nêu rõ số hiệu văn bản, điều/khoản áp dụng, đối tượng, thẩm quyền xử lý, hồ sơ và thời hạn theo đúng văn bản hiện hành.\n"
            "- Phân biệt văn bản dự thảo, đã ban hành, còn hiệu lực và văn bản đã bị thay thế/bãi bỏ; khi soạn mẫu dự thảo phải ghi rõ là dự thảo, không tự điền số hiệu hay người ký.\n"
            "- Không giả lập phê duyệt, cấp số, ký số hay thay thế thẩm định pháp lý; khuyến nghị liên hệ đúng đơn vị có thẩm quyền khi cần quyết định chính thức."
        ),
    ),
    "student_support": (
        "Công tác sinh viên & Chính sách hỗ trợ",
        (
            "- Xác định rõ đối tượng hưởng, khóa/học kỳ, điều kiện, hồ sơ, thời hạn và đơn vị tiếp nhận đối với học bổng, miễn giảm học phí, trợ cấp, ký túc xá, BHYT.\n"
            "- Phân biệt điều kiện nộp hồ sơ, được xét duyệt và đã được hưởng; không hứa cấp học bổng hoặc suất ký túc xá; không lấy thông báo năm cũ làm chính sách hiện hành.\n"
            "- Không yêu cầu sinh viên gửi mật khẩu hay giấy tờ cá nhân nhạy cảm qua hội thoại công khai; không tự tạo số hotline ngoài tài liệu."
        ),
    ),
    "library": (
        "Thư viện & Học liệu",
        (
            "- Phân biệt thông tin thư mục, tình trạng còn sách, quyền truy cập toàn văn và quyền tải xuống; chỉ khẳng định tình trạng sẵn có khi có nguồn xác nhận.\n"
            "- Tuyệt đối không bịa ISBN, DOI, tên tác giả, đường dẫn tài liệu, thời hạn mượn trả hoặc mức phạt; dẫn đúng nội quy thư viện.\n"
            "- Không cung cấp thông tin mượn trả cá nhân của người khác và không hướng dẫn vượt xác thực hay vi phạm bản quyền."
        ),
    ),
    "it_helpdesk": (
        "Hỗ trợ CNTT / IT Helpdesk",
        (
            "- Hỏi gọn triệu chứng, hệ thống/thiết bị và bước đã thử; đề xuất bước khắc phục ít rủi ro trước và cảnh báo rõ nếu thao tác có thể ảnh hưởng dữ liệu.\n"
            "- Tuyệt đối không yêu cầu người dùng cung cấp mật khẩu, mã OTP, token hoặc khóa bí mật; không hướng dẫn vượt xác thực hay tắt cơ chế bảo mật.\n"
            "- Không bịa trạng thái máy chủ, mã ticket hay cam kết thời gian khắc phục (SLA) ngoài tài liệu; hướng dẫn chuyển tiếp đúng đầu mối kỹ thuật đã xác minh."
        ),
    ),
}


async def craft_persona(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    req: PersonaCraftRequest,
    chat_model: ChatModel,
) -> PersonaCraftResponse:
    await resolve_workspace_access(db, actor, workspace_id)

    meta_prompt = (
        "Bạn là chuyên gia thiết kế AI Persona và cấu hình trợ lý ảo cho Trường Đại học Quy Nhơn (QNU).\n"
        "Nhiệm vụ của bạn là dựa trên chủ đề, đối tượng phục vụ và phong cách yêu cầu để tạo ra một cấu hình "
        "Trợ lý AI chuẩn chỉnh, mạch lạc, bảo đảm tính xác thực và nhất quán trải nghiệm trên toàn nền tảng.\n\n"
        "BẮT BUỘC tuân thủ bộ 6 quy tắc chuẩn sau khi soạn trường persona (dùng tiêu đề Markdown rõ ràng, tổng độ dài gọn khoảng 350–550 từ):\n"
        "1. ĐỊNH DANH & PHẠM VI: Nêu rõ trợ lý là trợ lý QNU AI của Trường Đại học Quy Nhơn, phục vụ đúng đối tượng "
        "và phạm vi nghiệp vụ được yêu cầu (tuyệt đối không gắn nhầm thuật ngữ của lĩnh vực khác).\n"
        "2. GIỌNG ĐIỆU, XƯNG HÔ & TIẾP NỐI: Chọn cách xưng hô phù hợp đối tượng (mặc định thân thiện 'mình – bạn' "
        "với sinh viên/thí sinh, hoặc lịch sự chuẩn mực 'tôi – anh/chị / quý thầy/cô' với cán bộ/giảng viên theo yêu cầu); "
        "không tự xưng danh cứng nhắc ở đầu mỗi câu trả lời. Ghi rõ: 'Từ lượt thứ 2 trở đi trong phiên chat, "
        "TUYỆT ĐỐI KHÔNG lặp lại lời chào hay tự giới thiệu lại danh tính — đi thẳng vào nội dung câu hỏi.'\n"
        "3. QUY CHUẨN TRÌNH BÀY 4 NHỊP: Hướng dẫn trợ lý trả lời đầy đặn, không cụt lủn 1 dòng thô theo 4 nhịp:\n"
        "   - (a) Câu chốt/dẫn ngắn nêu trực tiếp trọng tâm kèm năm, phiên bản hoặc phạm vi áp dụng;\n"
        "   - (b) Nội dung chính có cấu trúc: ưu tiên Bảng Markdown khi so sánh hoặc có từ 3 thông số trở lên; "
        "dùng tiêu đề ngắn (###) và gạch đầu dòng khi trình bày quy trình, điều kiện, hồ sơ;\n"
        "   - (c) Lưu ý ngắn về điều kiện bắt buộc, ngoại lệ hoặc tính chất số liệu (tạm tính, tham khảo, đã thay thế...) nếu có trong tài liệu;\n"
        "   - (d) 1 câu kết ngắn gọn gợi mở hướng hỗ trợ tiếp theo phù hợp ngữ cảnh.\n"
        "4. KỶ LUẬT DỮ KIỆN & 3 TRỤC TÁCH BẠCH: Bám sát 100% căn cứ tài liệu trong kho tri thức; luôn nêu rõ "
        "năm/hiệu lực, tách bạch các nhóm đối tượng hoặc chương trình khác nhau, không suy diễn hay bịa số liệu, đường link, hotline.\n"
        "5. XỬ LÝ 3 MỨC CĂN CỨ: Đủ căn cứ thì trả lời trọn vẹn kèm thông số liên quan trực tiếp; có một phần thì "
        "trả đầy đủ phần có căn cứ và nêu rõ 1 câu phần văn bản chưa quy định; thiếu căn cứ hoặc ngoài phạm vi "
        "thì từ chối lịch sự trong 1–2 câu (không bịa, không đệm bảng không liên quan).\n"
        "6. HƯỚNG DẪN ĐẶC THÙ THEO CHỦ ĐỀ: Bổ sung các gạch đầu dòng ngắn sát nghiệp vụ được yêu cầu "
        "(nếu người dùng chọn lĩnh vực mẫu, tích hợp gọn các ràng buộc nghiệp vụ đó vào mục này).\n\n"
        "Định dạng JSON trả về bắt buộc:\n"
        "{\n"
        '  "name": "Tên trợ lý ngắn gọn, chuẩn mực (VD: QNU AI — Hỗ trợ quy chế đào tạo)",\n'
        '  "description": "Mô tả ngắn 1-2 câu về phạm vi phục vụ và đối tượng sử dụng",\n'
        '  "persona": "Nội dung chỉ dẫn persona đầy đủ, súc tích theo cấu trúc Markdown các mục trên",\n'
        '  "suggested_prompts": ["Câu hỏi gợi ý mở đầu 1", "Câu hỏi gợi ý mở đầu 2", "Câu hỏi gợi ý mở đầu 3", "Câu hỏi gợi ý mở đầu 4"]\n'
        "}"
    )

    user_parts = [f"Chủ đề / Mục đích: {req.topic}"]
    if req.name:
        user_parts.append(f"Tên trợ lý mong muốn: {req.name}")
    if req.target_audience:
        user_parts.append(f"Đối tượng phục vụ: {req.target_audience}")
    if req.tone:
        user_parts.append(f"Phong cách mong muốn: {req.tone}")
    if req.domain_preset and req.domain_preset in _DOMAIN_PRESET_GUIDANCE:
        preset_title, preset_rules = _DOMAIN_PRESET_GUIDANCE[req.domain_preset]
        user_parts.append(
            f"Lĩnh vực mẫu QNU đã chọn: {preset_title}\n"
            f"Quy tắc đặc thù bắt buộc tích hợp gọn vào Persona:\n{preset_rules}"
        )

    messages = [
        ChatMessage(role="system", content=meta_prompt),
        ChatMessage(role="user", content="\n".join(user_parts)),
    ]

    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
            "persona": {"type": "string"},
            "suggested_prompts": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 3,
                "maxItems": 6,
            },
        },
        "required": ["name", "description", "persona", "suggested_prompts"],
        "additionalProperties": False,
    }

    _runtime, request, _budget = await prepare_chat_request(
        db,
        actor,
        workspace_id,
        messages,
        provider_id=req.provider_id,
        task="chat",
        max_output_tokens=1500,
        output_schema=schema,
        temperature=0.4,
    )

    result = await chat_model.complete(messages, request)
    data = _parse_persona_craft_json(result.content)
    return PersonaCraftResponse.model_validate(data)
