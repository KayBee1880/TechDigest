from datetime import timedelta
from unittest.mock import Mock, patch

import pytest

from app.extensions import db
from app.models import Article, ArticleSource, ProcessingFailure, Summary
from app.utils.time import utc_now
from scripts import run_production_pipeline as pipeline


@pytest.fixture(autouse=True)
def mock_ingestion():
    # Sources default to is_active=True, so without this run_pipeline() would really call
    # the RSS client for every fixture source. Ingestion has its own tests; patching it here
    # keeps this file at zero live network calls like the rest of the suite.
    with patch("scripts.run_production_pipeline.NewsIngestionService") as mock_cls:
        yield mock_cls.return_value


@pytest.fixture(autouse=True)
def mock_ai_provider():
    # Keeps the quota check deterministic regardless of this machine's real AI_PROVIDER
    # env var: a plain Mock with no remaining_free_requests attribute behaves like
    # OllamaClient (no such concept), so run_pipeline() always falls back to the static
    # cap unless a test explicitly configures otherwise - same reason mock_ingestion exists.
    with patch("scripts.run_production_pipeline.get_ai_provider_client") as mock_fn:
        mock_fn.return_value = Mock(spec=["name"])
        yield mock_fn


@pytest.fixture(autouse=True)
def no_fallback_credentials(monkeypatch):
    # Same reasoning as mock_ai_provider, for the same real-environment-leakage reason:
    # this development machine's own .env has real CLOUDFLARE_ACCOUNT_ID/API_TOKEN values
    # (for manual verification against the real Workers AI API), which would otherwise
    # make build_fallback_client() return a real client here and nowhere else (e.g. CI),
    # silently changing this suite's behavior depending on whose machine runs it. Clearing
    # the env vars (rather than mocking build_fallback_client itself) keeps that function's
    # real implementation directly unit-testable below.
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)


def _make_source(name="Test Source", is_active=True):
    source = ArticleSource(
        name=name, source_type="rss", url=f"https://example.com/{name}", is_active=is_active
    )
    db.session.add(source)
    db.session.commit()
    return source


def _make_article(source, slug, raw_content="body", age_days=0, summary_status="pending"):
    article = Article(
        source_id=source.id,
        title=slug,
        url=f"https://example.com/{slug}",
        canonical_url=f"https://example.com/{slug}",
        title_hash="x" * 64,
        raw_content=raw_content,
        published_at=utc_now() - timedelta(days=age_days),
        summary_status=summary_status,
    )
    db.session.add(article)
    db.session.commit()
    return article


def test_run_pipeline_ingests_only_active_sources(mock_ingestion, app):
    active = _make_source("active")
    _make_source("inactive", is_active=False)

    pipeline.run_pipeline()

    assert [c.args[0].id for c in mock_ingestion.ingest.call_args_list] == [active.id]


@patch("scripts.run_production_pipeline.SummarizationService")
def test_run_pipeline_counts_successful_summaries(mock_service_cls, app):
    source = _make_source()
    _make_article(source, "a")
    _make_article(source, "b")

    attempted, succeeded = pipeline.run_pipeline()

    assert (attempted, succeeded) == (2, 2)
    assert mock_service_cls.return_value.summarize.call_count == 2


@patch("scripts.run_production_pipeline.SummarizationService")
def test_run_pipeline_marks_content_less_articles_unavailable_without_an_ai_call(
    mock_service_cls, app
):
    source = _make_source()
    empty = _make_article(source, "empty", raw_content="")
    real = _make_article(source, "real")

    attempted, succeeded = pipeline.run_pipeline()

    assert (attempted, succeeded) == (1, 1)
    db.session.refresh(empty)
    assert empty.summary_status == "unavailable"
    mock_service_cls.return_value.summarize.assert_called_once()
    assert mock_service_cls.return_value.summarize.call_args[0][0].id == real.id


@patch("scripts.run_production_pipeline.MAX_SUMMARIES_PER_RUN", 2)
@patch("scripts.run_production_pipeline.SummarizationService")
def test_run_pipeline_caps_attempts_per_run_and_takes_newest_first(mock_service_cls, app):
    source = _make_source()
    _make_article(source, "oldest", age_days=3)
    newest = _make_article(source, "newest", age_days=0)
    middle = _make_article(source, "middle", age_days=1)
    summarized = []
    mock_service_cls.return_value.summarize.side_effect = lambda a: summarized.append(a.id)

    attempted, _ = pipeline.run_pipeline()

    assert attempted == 2
    assert summarized == [newest.id, middle.id]


@patch("scripts.run_production_pipeline.MAX_SUMMARIES_PER_RUN", 1)
@patch("scripts.run_production_pipeline.SummarizationService")
def test_an_article_that_already_failed_is_retried_before_a_newer_untried_one(
    mock_service_cls, app
):
    # Regression test: a run that rate-limits every attempt (attempted == succeeded == 0,
    # a real production event) must not strand those articles behind an endless stream of
    # newer arrivals on later runs - the newest-first fallback alone can starve them
    # indefinitely if ingestion keeps outpacing MAX_SUMMARIES_PER_RUN.
    source = _make_source()
    already_failed = _make_article(source, "already-failed", age_days=1)
    db.session.add(
        ProcessingFailure(article_id=already_failed.id, attempt_number=1, error_message="429")
    )
    db.session.commit()
    _make_article(source, "brand-new", age_days=0)  # newer, but never attempted
    summarized = []
    mock_service_cls.return_value.summarize.side_effect = lambda a: summarized.append(a.id)

    pipeline.run_pipeline()

    assert summarized == [already_failed.id]


@patch("scripts.run_production_pipeline.SummarizationService")
def test_known_remaining_quota_caps_the_batch_below_the_static_ceiling(
    mock_service_cls, mock_ai_provider, app
):
    mock_ai_provider.return_value = Mock(remaining_free_requests=lambda: 2)
    source = _make_source()
    for i in range(5):
        _make_article(source, f"a{i}")

    attempted, _ = pipeline.run_pipeline()

    assert attempted == 2


@patch("scripts.run_production_pipeline.SummarizationService")
def test_zero_remaining_quota_skips_summarization_without_failing_the_job(
    mock_service_cls, mock_ai_provider, app
):
    # A known-exhausted daily quota is an expected condition, not a bug - the job must not
    # even attempt (which would just generate guaranteed 429s) and must not go red for it.
    mock_ai_provider.return_value = Mock(remaining_free_requests=lambda: 0)
    source = _make_source()
    _make_article(source, "a")

    attempted, succeeded = pipeline.run_pipeline()

    assert (attempted, succeeded) == (0, 0)
    assert pipeline.exit_code(attempted, succeeded) == 0
    mock_service_cls.return_value.summarize.assert_not_called()


@patch("scripts.run_production_pipeline.MAX_SUMMARIES_PER_RUN", 2)
@patch("scripts.run_production_pipeline.SummarizationService")
def test_unknown_quota_falls_back_to_the_static_cap(mock_service_cls, mock_ai_provider, app):
    mock_ai_provider.return_value = Mock(spec=["name"])  # no remaining_free_requests at all
    source = _make_source()
    for i in range(5):
        _make_article(source, f"a{i}")

    attempted, _ = pipeline.run_pipeline()

    assert attempted == 2


def test_build_fallback_client_returns_none_without_credentials(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)

    assert pipeline.build_fallback_client() is None


def test_build_fallback_client_returns_workers_ai_client_when_configured(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-123")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token-456")

    client = pipeline.build_fallback_client()

    assert client is not None
    assert client.name == "workers_ai"
    assert client.account_id == "acct-123"
    assert client.api_token == "token-456"


@patch("scripts.run_production_pipeline.SummarizationService")
def test_summarize_one_falls_through_to_fallback_when_primary_fails(mock_service_cls, app):
    source = _make_source()
    article = _make_article(source, "a")
    primary = Mock()
    fallback = Mock()
    mock_service_cls.return_value.summarize.side_effect = [RuntimeError("primary down"), None]

    result = pipeline.summarize_one(article, [primary, fallback])

    assert result is True
    clients_used = [call.kwargs["client"] for call in mock_service_cls.call_args_list]
    assert clients_used == [primary, fallback]
    assert ProcessingFailure.query.filter_by(article_id=article.id).count() == 0


@patch("scripts.run_production_pipeline.SummarizationService")
def test_summarize_one_logs_failure_when_every_client_in_the_chain_fails(mock_service_cls, app):
    source = _make_source()
    article = _make_article(source, "a")
    mock_service_cls.return_value.summarize.side_effect = [
        RuntimeError("primary down"),
        RuntimeError("fallback down too"),
    ]

    result = pipeline.summarize_one(article, [Mock(), Mock()])

    assert result is False
    db.session.refresh(article)
    assert article.summary_status == "pending"
    failure = ProcessingFailure.query.filter_by(article_id=article.id).one()
    assert "fallback down too" in failure.error_message


@patch("scripts.run_production_pipeline.SummarizationService")
def test_summarize_one_recovers_after_a_real_database_error_mid_attempt(mock_service_cls, app):
    # Regression test for a real production crash: two concurrent runs both selected the
    # same pending article before either committed, and the loser's attempt to insert a
    # Summary hit the real "summaries_article_id_key" unique constraint. Reproduced here
    # with a real conflicting row and a real failing commit, not a generic mocked
    # exception - a plain RuntimeError wouldn't have left the session needing a rollback.
    source = _make_source()
    article = _make_article(source, "a")
    db.session.add(Summary(article_id=article.id, provider="other", model_name="other"))
    db.session.commit()

    def fake_summarize(a):
        db.session.add(Summary(article_id=a.id, provider="workers_ai", model_name="m"))
        db.session.commit()  # raises IntegrityError: real unique constraint violation

    mock_service_cls.return_value.summarize.side_effect = fake_summarize

    result = pipeline.summarize_one(article, [Mock()])

    assert result is False
    failure = ProcessingFailure.query.filter_by(article_id=article.id).one()
    assert "duplicate key" in failure.error_message.lower()


@patch("scripts.run_production_pipeline.build_fallback_client")
@patch("scripts.run_production_pipeline.SummarizationService")
def test_run_pipeline_uses_the_fallback_exclusively_once_primary_quota_is_exhausted(
    mock_service_cls, mock_build_fallback, mock_ai_provider, app
):
    mock_ai_provider.return_value = Mock(remaining_free_requests=lambda: 0)
    fallback = Mock()
    mock_build_fallback.return_value = fallback
    source = _make_source()
    _make_article(source, "a")

    attempted, succeeded = pipeline.run_pipeline()

    assert (attempted, succeeded) == (1, 1)
    clients_used = [call.kwargs["client"] for call in mock_service_cls.call_args_list]
    assert clients_used == [fallback]  # primary never even attempted


@patch("scripts.run_production_pipeline.SummarizationService")
def test_run_pipeline_still_skips_summarization_when_quota_exhausted_and_no_fallback(
    mock_service_cls, mock_ai_provider, app
):
    # no_fallback_credentials (autouse) already clears the Cloudflare env vars, so
    # build_fallback_client() genuinely returns None here - unchanged behavior from
    # before this feature existed, the same scenario test_zero_remaining_quota_... covers.
    mock_ai_provider.return_value = Mock(remaining_free_requests=lambda: 0)
    source = _make_source()
    _make_article(source, "a")

    attempted, succeeded = pipeline.run_pipeline()

    assert (attempted, succeeded) == (0, 0)
    mock_service_cls.assert_not_called()


@patch("scripts.run_production_pipeline.SummarizationService")
def test_failed_attempt_is_logged_and_article_stays_pending_for_the_next_run(
    mock_service_cls, app
):
    source = _make_source()
    article = _make_article(source, "a")
    mock_service_cls.return_value.summarize.side_effect = RuntimeError("upstream down")

    attempted, succeeded = pipeline.run_pipeline()

    assert (attempted, succeeded) == (1, 0)
    db.session.refresh(article)
    assert article.summary_status == "pending"
    failure = ProcessingFailure.query.filter_by(article_id=article.id).one()
    assert failure.attempt_number == 1
    assert "upstream down" in failure.error_message


@patch("scripts.run_production_pipeline.SummarizationService")
def test_article_is_marked_failed_once_attempts_are_exhausted(mock_service_cls, app):
    source = _make_source()
    article = _make_article(source, "a")
    for n in range(1, pipeline.MAX_ATTEMPTS):
        db.session.add(
            ProcessingFailure(article_id=article.id, attempt_number=n, error_message="x")
        )
    db.session.commit()
    mock_service_cls.return_value.summarize.side_effect = RuntimeError("still down")

    pipeline.run_pipeline()

    db.session.refresh(article)
    assert article.summary_status == "failed"


def test_exit_code_fails_the_job_only_when_work_was_attempted_and_none_succeeded():
    assert pipeline.exit_code(attempted=5, succeeded=0) == 1
    assert pipeline.exit_code(attempted=5, succeeded=1) == 0
    assert pipeline.exit_code(attempted=0, succeeded=0) == 0
