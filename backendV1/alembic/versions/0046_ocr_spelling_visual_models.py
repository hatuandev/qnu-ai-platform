"""Add ordered visual_provider_ids list to ocr_spelling_defaults."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0046_ocr_spelling_visual_models"
down_revision = "0045_ocr_spelling_defaults_vision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ocr_spelling_defaults",
        sa.Column(
            "visual_provider_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.execute(
        sa.text(
            "UPDATE ocr_spelling_defaults "
            "SET visual_provider_ids = jsonb_build_array(visual_provider_id) "
            "WHERE visual_provider_id IS NOT NULL AND visual_provider_ids = '[]'::jsonb"
        )
    )


def downgrade() -> None:
    op.drop_column("ocr_spelling_defaults", "visual_provider_ids")
