"""Add domain_glossary to ocr_spelling_defaults.

Stores a workspace-agnostic QNU/domain glossary JSONB array on ocr_spelling_defaults
so spelling passes preserve official acronyms, unit names, and university terms.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0043_ocr_spelling_defaults_glossary"
down_revision = "0042_model_defaults_chat_visible_providers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ocr_spelling_defaults",
        sa.Column(
            "domain_glossary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("ocr_spelling_defaults", "domain_glossary")
