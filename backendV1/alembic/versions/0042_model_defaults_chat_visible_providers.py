"""Add chat_visible_provider_ids allowlist column to model_defaults.

NULL means unrestricted (all active chat models are visible in Q&A selectors);
a non-empty JSONB list of provider IDs limits selectable chat models to that set.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0042_model_defaults_chat_visible_providers"
down_revision = "0041_assistant_publication_unlimited_turns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_defaults",
        sa.Column(
            "chat_visible_provider_ids",
            postgresql.JSONB(none_as_null=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("model_defaults", "chat_visible_provider_ids")
