"""Add kb_chunk_edges table for run-scoped cross-document graph edges."""

import sqlalchemy as sa

from alembic import op

revision = "0049_kb_chunk_edges"
down_revision = "0048_kb_source_document_number"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kb_chunk_edges",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("collection_id", sa.String(length=64), nullable=False),
        sa.Column("source_chunk_id", sa.String(length=64), nullable=False),
        sa.Column("target_chunk_id", sa.String(length=64), nullable=False),
        sa.Column("edge_type", sa.String(length=32), nullable=False),
        sa.Column("attr_label", sa.String(length=160), nullable=True),
        sa.Column("match_key", sa.String(length=160), nullable=True),
        sa.Column("rank_order", sa.Integer(), nullable=False, server_default="0"),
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
            name="fk_kb_chunk_edge_run",
        ),
        sa.ForeignKeyConstraint(
            ["source_chunk_id"],
            ["kb_index_chunks.id"],
            ondelete="CASCADE",
            name="fk_kb_chunk_edge_source",
        ),
        sa.ForeignKeyConstraint(
            ["target_chunk_id"],
            ["kb_index_chunks.id"],
            ondelete="CASCADE",
            name="fk_kb_chunk_edge_target",
        ),
        sa.UniqueConstraint(
            "run_id",
            "source_chunk_id",
            "target_chunk_id",
            "edge_type",
            name="uq_kb_chunk_edge",
        ),
        sa.CheckConstraint(
            "edge_type IN ('lookup_appendix','document_citation')",
            name="ck_kb_chunk_edge_type",
        ),
        sa.CheckConstraint("rank_order >= 0", name="ck_kb_chunk_edge_rank"),
    )
    op.create_index(
        "ix_kb_chunk_edges_lookup",
        "kb_chunk_edges",
        ["run_id", "source_chunk_id", "edge_type", "rank_order"],
    )
    op.create_index(
        "ix_kb_chunk_edges_run",
        "kb_chunk_edges",
        ["run_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_kb_chunk_edges_run", table_name="kb_chunk_edges")
    op.drop_index("ix_kb_chunk_edges_lookup", table_name="kb_chunk_edges")
    op.drop_table("kb_chunk_edges")
