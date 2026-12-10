"""Workspace-authorized assistant configuration; no credential copies."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from qnu.domains.knowledge.compilation.models import utcnow
from qnu.platform.database import Base


class Assistant(Base):
    __tablename__ = "chat_assistants"
    __table_args__ = (
        # Bindings live in ``chat_assistant_collections`` and enforce existence;
        # ``collection_id`` is only a mirror of the first one, so it may be NULL
        # for an assistant saved before any collection is attached.
        UniqueConstraint("id", "workspace_id", "collection_id", name="uq_chat_assistant_scope"),
        UniqueConstraint("id", "workspace_id", name="uq_chat_assistant_identity"),
        CheckConstraint(
            "revision >= 1 AND top_k BETWEEN 1 AND 20 AND history_turns BETWEEN 0 AND 10 AND max_output_tokens > 0",
            name="ck_chat_assistant_config",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    collection_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    persona: Mapped[str] = mapped_column(Text, nullable=False, default="")
    chat_provider_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="RESTRICT")
    )
    revision: Mapped[int] = mapped_column(nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    top_k: Mapped[int] = mapped_column(nullable=False, default=5)
    history_turns: Mapped[int] = mapped_column(nullable=False, default=3)
    max_output_tokens: Mapped[int | None] = mapped_column(nullable=True)
    rag_policy: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    @property
    def suggested_prompts(self) -> list[str]:
        if isinstance(self.rag_policy, dict):
            return self.rag_policy.get("suggested_prompts") or []
        return []

    @property
    def temperature(self) -> float | None:
        if isinstance(self.rag_policy, dict):
            return self.rag_policy.get("temperature")
        return None

    @property
    def allow_export_docx(self) -> bool:
        return bool(isinstance(self.rag_policy, dict) and self.rag_policy.get("allow_export_docx"))

    @property
    def allow_export_pdf(self) -> bool:
        return bool(isinstance(self.rag_policy, dict) and self.rag_policy.get("allow_export_pdf"))

    @property
    def allow_export_xlsx(self) -> bool:
        return bool(isinstance(self.rag_policy, dict) and self.rag_policy.get("allow_export_xlsx"))

    @property
    def visible_chat_provider_ids(self) -> list[str] | None:
        if isinstance(self.rag_policy, dict):
            raw = self.rag_policy.get("visible_chat_provider_ids")
            if isinstance(raw, list):
                return [str(v).strip() for v in raw if isinstance(v, str) and v.strip()]
        return None

    @property
    def fallback_chat_provider_ids(self) -> list[str]:
        if isinstance(self.rag_policy, dict):
            raw = self.rag_policy.get("fallback_chat_provider_ids")
            if isinstance(raw, list):
                return list(
                    dict.fromkeys(str(v).strip() for v in raw if isinstance(v, str) and v.strip())
                )[:5]
        return []


class AssistantCollection(Base):
    """Collections an assistant answers from; ``position`` keeps the request order.

    ``chat_assistants.collection_id`` stays as the first binding so older readers and
    pinned history keep working; this table is the authoritative set.
    """

    __tablename__ = "chat_assistant_collections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["assistant_id", "workspace_id"],
            ["chat_assistants.id", "chat_assistants.workspace_id"],
            ondelete="CASCADE",
            name="fk_assistant_collection_link",
        ),
        ForeignKeyConstraint(
            ["collection_id", "workspace_id"],
            ["kb_collections.id", "kb_collections.workspace_id"],
            ondelete="RESTRICT",
            name="fk_assistant_collection_target",
        ),
        Index("ix_chat_assistant_collections_collection", "workspace_id", "collection_id"),
    )
    assistant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    collection_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
