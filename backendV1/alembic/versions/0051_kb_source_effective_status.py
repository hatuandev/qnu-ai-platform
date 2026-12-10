"""Add effective_status and superseded_by_note to kb_sources."""

import sqlalchemy as sa

from alembic import op

revision = "0051_kb_source_effective_status"
down_revision = "0050_kb_index_relations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kb_sources",
        sa.Column(
            "effective_status",
            sa.String(length=24),
            nullable=False,
            server_default="active",
        ),
    )
    op.add_column(
        "kb_sources",
        sa.Column("superseded_by_note", sa.String(length=255), nullable=True),
    )
    op.create_check_constraint(
        "ck_kb_source_effective_status",
        "kb_sources",
        "effective_status IN ('active', 'superseded', 'expired')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_kb_source_effective_status", "kb_sources", type_="check")
    op.drop_column("kb_sources", "superseded_by_note")
    op.drop_column("kb_sources", "effective_status")
