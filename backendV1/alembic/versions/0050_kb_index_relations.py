"""Add kb_index_relations sidecar table for run-scoped Layer-1/Layer-2 relation contracts."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0050_kb_index_relations"
down_revision = "0049_kb_chunk_edges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kb_index_relations",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("collection_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.String(length=48), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id", "collection_id"],
            ["kb_index_runs.id", "kb_index_runs.workspace_id", "kb_index_runs.collection_id"],
            ondelete="CASCADE",
            name="fk_kb_index_relation_run",
        ),
        sa.UniqueConstraint(
            "run_id",
            "kind",
            "target_id",
            name="uq_kb_index_relation_target",
        ),
        sa.CheckConstraint(
            "kind IN ('document_identity','chunk_meta')",
            name="ck_kb_index_relation_kind",
        ),
    )
    op.create_index(
        "ix_kb_index_relations_lookup",
        "kb_index_relations",
        ["run_id", "kind", "target_id"],
    )
    op.create_index(
        "ix_kb_index_relations_run",
        "kb_index_relations",
        ["run_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_kb_index_relations_run", table_name="kb_index_relations")
    op.drop_index("ix_kb_index_relations_lookup", table_name="kb_index_relations")
    op.drop_table("kb_index_relations")
