"""Allow unlimited turns per session on assistant_publications.

Makes max_turns_per_session nullable (NULL = unlimited) and updates the
ck_assistant_publication_config check constraint accordingly.
"""

import sqlalchemy as sa

from alembic import op

revision = "0041_assistant_publication_unlimited_turns"
down_revision = "0040_assistant_publication_allowed_embed_origins"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_assistant_publication_config",
        "assistant_publications",
        type_="check",
    )
    op.alter_column(
        "assistant_publications",
        "max_turns_per_session",
        existing_type=sa.Integer(),
        nullable=True,
    )
    op.create_check_constraint(
        "ck_assistant_publication_config",
        "assistant_publications",
        "revision >= 1 AND (max_turns_per_session IS NULL OR max_turns_per_session BETWEEN 1 AND 100)"
        " AND (daily_token_budget IS NULL OR daily_token_budget >= 1000)",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE assistant_publications SET max_turns_per_session = 15 WHERE max_turns_per_session IS NULL"
    )
    op.drop_constraint(
        "ck_assistant_publication_config",
        "assistant_publications",
        type_="check",
    )
    op.alter_column(
        "assistant_publications",
        "max_turns_per_session",
        existing_type=sa.Integer(),
        nullable=False,
    )
    op.create_check_constraint(
        "ck_assistant_publication_config",
        "assistant_publications",
        "revision >= 1 AND max_turns_per_session BETWEEN 1 AND 100"
        " AND (daily_token_budget IS NULL OR daily_token_budget >= 1000)",
    )
