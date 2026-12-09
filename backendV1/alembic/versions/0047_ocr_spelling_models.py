"""Add ordered spelling_provider_ids list to ocr_spelling_defaults."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0047_ocr_spelling_models"
down_revision = "0046_ocr_spelling_visual_models"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ocr_spelling_defaults",
        sa.Column(
            "spelling_provider_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("ocr_spelling_defaults", "spelling_provider_ids")
