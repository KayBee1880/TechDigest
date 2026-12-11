import os
import sys

from sqlalchemy import func

from app import create_app
from app.clients.ai_provider import AIProviderClient, get_ai_provider_client
from app.extensions import db
from app.models import Article, ArticleSource, ProcessingFailure
from app.services.news_ingestion_service import NewsIngestionService
from app.services.summarization_service import SummarizationService

MAX_ATTEMPTS = 5
# A static ceiling, kept deliberately conservative: it's the fallback for when the live
# quota check below can't run at all, not the primary mechanism for respecting it. The
# real per-run limit in the common case is still `remaining` (today's actual leftover
# OpenRouter quota) via budget = min(this, remaining) below - raised to match OpenRouter's
# own 50/day cap rather than trickling 10 at a time, since GitHub's cron is now firing only
# ~2x/day and 10/run left most of each day's real quota unused while articles piled up.
MAX_SUMMARIES_PER_RUN = 50
# Used only when the primary provider's quota is known exhausted and a fallback is
# configured - Workers AI's real, measured cost for this workload (~2-3 neurons/call
# against a 10,000/day budget) leaves far more headroom than OpenRouter's 50/day ever
# did. Sized deliberately high (not just "bigger than 50") to let a backlog of stale
# pending articles actually drain in a handful of runs rather than trickle out over
# weeks - 1000 calls costs ~2,000-3,000 neurons, well inside the 10,000/day ceiling.
MAX_FALLBACK_SUMMARIES_PER_RUN = 1000


def build_fallback_client() -> AIProviderClient | None:
    """A Workers AI client, if credentials for it are configured; None otherwise (e.g.
    local dev, or before the Cloudflare side of this feature is set up) - this feature
    is opt-in, not required for the pipeline to keep working as it already did."""
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID")
    api_token = os.environ.get("CLOUDFLARE_API_TOKEN")
    if not account_id or not api_token:
        return None

    from app.clients.workers_ai import WorkersAIClient

    return WorkersAIClient(
        account_id=account_id,
        api_token=api_token,
        model=os.environ.get("WORKERS_AI_MODEL", "@cf/meta/llama-3.1-8b-instruct-fp8-fast"),
    )


def build_client_chain(fallback: AIProviderClient | None, primary_quota_exhausted: bool) -> list:
    """Clients to try, in order, for this run. Skips the primary entirely once its quota
    is already known to be exhausted - calling it anyway would just be a guaranteed-to-fail
    request burning a retry slot for nothing."""
    if primary_quota_exhausted and fallback is not None:
        return [fallback]

    chain = [get_ai_provider_client()]
    if fallback is not None:
        chain.append(fallback)
    return chain


def summarize_one(article: Article, clients: list) -> bool | None:
    """True if summarized, False if every client in the chain failed, None if nothing
    was attempted. Tries each client in order - so a per-article failure on the primary
    (a rate-limit spike, a transient error) falls through to the fallback immediately,
    not just when the primary's whole-day quota is known exhausted in advance."""
    if article.summary_status == "completed":
        return None

    if not article.raw_content:
        article.summary_status = "unavailable"
        db.session.commit()
        return None

    attempt_number = ProcessingFailure.query.filter_by(article_id=article.id).count() + 1
    last_exc: Exception | None = None

    for client in clients:
        try:
            SummarizationService(client=client).summarize(article)
            print(f"{article.id}: {article.title!r} -> {article.category} (via {client.name})")
            return True
        except Exception as exc:
            # SummarizationService.summarize() commits - a failure there (e.g. a real
            # database-level error) leaves the session in a broken, rolled-back state that
            # raises PendingRollbackError on the very next use. Roll back immediately so the
            # next client attempt, or the ProcessingFailure write below, can actually run.
            db.session.rollback()
            last_exc = exc

    db.session.add(
        ProcessingFailure(
            article_id=article.id, attempt_number=attempt_number, error_message=str(last_exc)
        )
    )
    if attempt_number >= MAX_ATTEMPTS:
        article.summary_status = "failed"
    db.session.commit()
    print(f"{article.id}: {article.title!r} -> FAILED attempt {attempt_number} ({last_exc})")
    return False


def remaining_free_requests() -> int | None:
    """How many free-tier AI requests are left today, if the configured primary provider
    can report that (currently only OpenRouter can); None if unknown, e.g. local dev's
    Ollama, which has no such quota, or the check itself failing."""
    client = get_ai_provider_client()
    check = getattr(client, "remaining_free_requests", None)
    return check() if check is not None else None


def select_pending(limit: int) -> list[Article]:
    """Pending articles to attempt this run: articles that have already failed at least
    once come first (so a brief rate-limit spike can't strand them behind an endless
    stream of newer arrivals), newest first within each group."""
    failure_counts = (
        db.session.query(
            ProcessingFailure.article_id.label("article_id"),
            func.count(ProcessingFailure.id).label("failures"),
        )
        .group_by(ProcessingFailure.article_id)
        .subquery()
    )
    return (
        Article.query.outerjoin(failure_counts, Article.id == failure_counts.c.article_id)
        .filter(Article.summary_status == "pending")
        .order_by(
            func.coalesce(failure_counts.c.failures, 0).desc(),
            Article.published_at.desc(),
        )
        .limit(limit)
        .all()
    )


def run_pipeline() -> tuple[int, int]:
    """Ingest, then summarize pending articles. Returns (attempted, succeeded)."""
    ingestion_service = NewsIngestionService()
    sources = ArticleSource.query.filter_by(is_active=True).all()

    for source in sources:
        job = ingestion_service.ingest(source)
        print(
            f"{source.name}: {job.status} "
            f"({job.articles_created} new / {job.articles_found} found)"
        )

    # Articles with no body text can never be summarized; resolve them in bulk first so
    # they don't use up the per-run budget meant for articles that actually can be.
    Article.query.filter(
        Article.summary_status == "pending",
        db.or_(Article.raw_content.is_(None), Article.raw_content == ""),
    ).update({"summary_status": "unavailable"}, synchronize_session=False)
    db.session.commit()

    fallback = build_fallback_client()
    if fallback is not None:
        print(f"Fallback provider configured: {fallback.name}")

    budget = MAX_SUMMARIES_PER_RUN
    remaining = remaining_free_requests()
    primary_quota_exhausted = False
    if remaining is not None:
        print(f"OpenRouter free-tier requests remaining today: {remaining}")
        if remaining > 0:
            budget = min(budget, remaining)
        elif fallback is not None:
            primary_quota_exhausted = True
            budget = MAX_FALLBACK_SUMMARIES_PER_RUN
        else:
            budget = 0

    clients = build_client_chain(fallback, primary_quota_exhausted)
    pending = select_pending(budget)
    if budget == 0:
        print("No free-tier quota remaining today - skipping summarization this run.")
    else:
        print(f"Summarizing {len(pending)} pending article(s) (retries first, then newest)...")

    results = [summarize_one(article, clients) for article in pending]
    attempted = sum(1 for r in results if r is not None)
    succeeded = sum(1 for r in results if r)
    print(f"Summarized {succeeded} of {attempted} attempted.")
    return attempted, succeeded


def exit_code(attempted: int, succeeded: int) -> int:
    # Per-article failures are handled and retried on later runs, so they don't fail the
    # job on their own. But a run that attempted work and got *none* of it through means
    # something systemic is wrong (a retired model, a bad key, an outage) - and that must
    # show up as a red run instead of a green one, or it can go unnoticed for weeks.
    return 1 if attempted and not succeeded else 0


if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        attempted, succeeded = run_pipeline()
    code = exit_code(attempted, succeeded)
    if code:
        print(f"All {attempted} summarization attempt(s) this run failed - failing the job.")
    sys.exit(code)
