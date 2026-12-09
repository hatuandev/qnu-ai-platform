"""Add 'mistral' to ck_provider_type constraint for Mistral OCR."""

from sqlalchemy import text

from alembic import op

revision = "0044_mistral_ocr"
down_revision = "0043_ocr_spelling_defaults_glossary"
branch_labels = None
depends_on = None

PREVIOUS_TYPES = "'openai_compatible','gemini','local','ollama','llamacpp','mineru'"
NEW_TYPES = "'openai_compatible','gemini','local','ollama','llamacpp','mineru','mistral'"


def replace_types(allowed: str) -> None:
    op.drop_constraint("ck_provider_type", "providers", type_="check")
    op.create_check_constraint("ck_provider_type", "providers", f"provider_type IN ({allowed})")


def upgrade() -> None:
    replace_types(NEW_TYPES)
    op.execute(
        text(
            "UPDATE providers SET provider_type = 'mistral' "
            "WHERE provider_type = 'openai_compatible' AND extra_config->>'api_type' = 'mistral'"
        )
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        op.execute(
            text(
                "UPDATE providers SET provider_type = 'openai_compatible' "
                "WHERE provider_type = 'mistral' AND extra_config->>'api_type' = 'mistral'"
            )
        )
        if op.get_bind().execute(
            text("SELECT 1 FROM providers WHERE provider_type = 'mistral' LIMIT 1")
        ).first():
            raise RuntimeError(
                "Mistral provider rows exist; delete or reassign them before downgrading."
            )
    replace_types(PREVIOUS_TYPES)
