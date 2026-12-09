"""Add optional manual document_number override to kb_sources."""

import sqlalchemy as sa

from alembic import op

revision = "0048_kb_source_document_number"
down_revision = "0047_ocr_spelling_models"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kb_sources",
        sa.Column("document_number", sa.String(length=120), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("kb_sources", "document_number")
