"""Read lightweight workflow status for the latest revisions already authorized by the list."""

from collections import defaultdict

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.compilation.models import CompilationRun
from qnu.domains.knowledge.compilation.review.models import CompilationReview
from qnu.domains.knowledge.policies.capabilities import SummaryCapabilities
from qnu.domains.knowledge.preparation.models import PreparationIntent
from qnu.domains.knowledge.publication.models import CompiledVersion
from qnu.domains.knowledge.sources.schemas import SourceReviewOverview
from qnu.domains.ocr.models import OcrProcessingRun, utcnow
from qnu.domains.ocr.review.models import (
    SpellingDisposition,
    SpellingReview,
    SpellingRun,
    TextVersion,
)


def spelling_status(checks, now):
    if not checks:
        return "waiting", 0
    latest = max(checks, key=lambda c: c.pass_number)
    all_passes_complete = all(
        c.status == "completed" and c.total is not None and c.checked == c.total for c in checks
    ) and {c.pass_number for c in checks} == set(range(1, max(c.total_passes for c in checks) + 1))
    # Multi-pass checks aggregate + visually verify previous passes into the final pass.
    # Once all passes finish, the highest pass is the single source of truth shown in /review
    # (including suggestions cleared by visual verification and user dispositions on that pass).
    if latest.reviewed:
        pending = 0
    elif all_passes_complete:
        pending = max(0, latest.suggestions - latest.ignored)
    else:
        pending = max(
            (max(0, c.suggestions - c.ignored) for c in checks if not c.reviewed),
            default=0,
        )
    if any(c.status == "running" and c.expires_at > now for c in checks):
        return "running", pending
    if any(c.status != "completed" for c in checks):
        return "failed", pending
    if all(c.scope == "skipped" for c in checks):
        return "skipped", 0
    if (
        latest.status == "completed"
        and latest.reviewed
        and latest.total is not None
        and latest.checked == latest.total
    ):
        return ("selected" if latest.scope == "selected" else "complete"), 0
    if {c.pass_number for c in checks} != set(range(1, max(c.total_passes for c in checks) + 1)):
        return "partial", pending
    if any(c.total is None or c.checked != c.total for c in checks):
        return "partial", pending
    if pending:
        return "pending", pending
    return ("selected" if any(c.scope == "selected" for c in checks) else "complete"), 0


async def list_review_overviews(
    db: AsyncSession,
    revision_ids: list[str],
    processing: dict[str, OcrProcessingRun],
    capabilities: SummaryCapabilities,
) -> dict[str, SourceReviewOverview]:
    if not revision_ids:
        return {}
    latest_review_id = (
        select(CompilationReview.id)
        .where(CompilationReview.compilation_run_id == CompilationRun.id)
        .order_by(CompilationReview.created_at.desc(), CompilationReview.id.desc())
        .limit(1)
        .correlate(CompilationRun)
        .scalar_subquery()
    )
    preparation = {
        row.revision_id: row
        for row in await db.execute(
            select(
                PreparationIntent.revision_id,
                PreparationIntent.status,
                PreparationIntent.ocr_run_id,
                PreparationIntent.text_version,
                CompilationRun.id.label("compilation_id"),
                CompiledVersion.status.label("version_status"),
                CompilationReview.status.label("compilation_review_status"),
                CompilationReview.verdict.label("compilation_review_verdict"),
            )
            .outerjoin(
                CompilationRun,
                (CompilationRun.id == PreparationIntent.compilation_run_id)
                & (CompilationRun.status == "completed"),
            )
            .outerjoin(CompiledVersion, CompiledVersion.compilation_run_id == CompilationRun.id)
            .outerjoin(CompilationReview, CompilationReview.id == latest_review_id)
            .where(PreparationIntent.revision_id.in_(revision_ids))
            .order_by(
                PreparationIntent.revision_id,
                PreparationIntent.created_at.desc(),
                PreparationIntent.id.desc(),
            )
            .distinct(PreparationIntent.revision_id)
        )
    }
    run_ids = [
        run.id
        for run in processing.values()
        if run.status in {"completed", "completed_with_warnings"}
    ]
    text_versions = (
        dict(
            (
                await db.execute(
                    select(TextVersion.run_id, func.max(TextVersion.version))
                    .where(TextVersion.run_id.in_(run_ids))
                    .group_by(TextVersion.run_id)
                )
            ).all()
        )
        if run_ids
        else {}
    )
    checks_by_run = defaultdict(list)
    if run_ids:
        ignored = (
            select(func.count())
            .where(SpellingDisposition.check_id == SpellingRun.id)
            .correlate(SpellingRun)
            .scalar_subquery()
        )
        withheld = func.coalesce(
            func.jsonb_array_length(SpellingRun.trace["withheld_suggestions"]), 0
        )
        version_by_run = (
            select(
                OcrProcessingRun.id.label("run_id"),
                func.coalesce(func.max(TextVersion.version), 0).label("version"),
            )
            .outerjoin(TextVersion, TextVersion.run_id == OcrProcessingRun.id)
            .where(OcrProcessingRun.id.in_(run_ids))
            .group_by(OcrProcessingRun.id)
            .subquery()
        )
        rows = await db.execute(
            select(
                SpellingRun.run_id,
                SpellingRun.pass_number,
                SpellingRun.total_passes,
                SpellingRun.status,
                SpellingRun.expires_at,
                SpellingRun.trace["scope"].astext.label("scope"),
                SpellingRun.trace["total_evidence_count"].label("total"),
                func.jsonb_array_length(SpellingRun.checked_evidence_ids).label("checked"),
                (func.jsonb_array_length(SpellingRun.suggestions) + withheld).label("suggestions"),
                ignored.label("ignored"),
                SpellingReview.id.is_not(None).label("reviewed"),
            )
            .join(version_by_run, version_by_run.c.run_id == SpellingRun.run_id)
            .outerjoin(SpellingReview, SpellingReview.check_id == SpellingRun.id)
            .where(
                SpellingRun.trace["automatic_parent"].astext.is_(None),
                or_(
                    SpellingRun.version == version_by_run.c.version,
                    SpellingReview.reviewed_version == version_by_run.c.version,
                ),
            )
            .order_by(
                SpellingRun.run_id,
                SpellingRun.pass_number,
                SpellingRun.created_at.desc(),
                SpellingRun.id.desc(),
            )
            .distinct(SpellingRun.run_id, SpellingRun.pass_number)
        )
        for row in rows:
            checks_by_run[row.run_id].append(row)

    now = utcnow()
    result = {}
    for revision_id in revision_ids:
        run = processing.get(revision_id)
        prep = preparation.get(revision_id)
        run_id = run.id if run else None
        text_version = text_versions.get(run_id, 0)
        status, pending = spelling_status(checks_by_run.get(run_id, []), now)
        current_draft = (
            prep
            and prep.status == "ready"
            and prep.ocr_run_id == run_id
            and prep.text_version == text_version
        )
        version_status = prep.version_status if current_draft else None
        compilation_id = prep.compilation_id if current_draft else None
        result[revision_id] = SourceReviewOverview(
            spelling=status,
            text_version=text_version,
            pending_count=pending,
            preparation_status=prep.status if prep else None,
            compilation_run_id=compilation_id,
            version_status=version_status,
            compilation_review_status=prep.compilation_review_status if current_draft else None,
            can_approve=bool(
                compilation_id
                and run
                and run.status == "completed"
                and capabilities.can_approve
                and version_status in {None, "draft"}
                and (version_status == "draft" or capabilities.can_register)
                and status in {"complete", "selected", "skipped"}
                and (
                    prep.compilation_review_status is None
                    or (
                        prep.compilation_review_status == "completed"
                        and prep.compilation_review_verdict == "passed"
                    )
                )
            ),
        )
    return result
