"""Add visual verification settings to ocr_spelling_defaults."""

import sqlalchemy as sa

from alembic import op

revision = "0045_ocr_spelling_defaults_vision"
down_revision = "0044_mistral_ocr"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ocr_spelling_defaults",
        sa.Column(
            "visual_verification_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.add_column(
        "ocr_spelling_defaults",
        sa.Column("visual_provider_id", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("ocr_spelling_defaults", "visual_provider_id")
    op.drop_column("ocr_spelling_defaults", "visual_verification_enabled")
