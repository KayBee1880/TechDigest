"""One-off remediation: resets Article rows stuck in summary_status="failed" back to
"pending", so the current (working) pipeline gets a real chance to summarize them.

Most of this project's "failed" articles are dead historical debris from a real past
outage (see docs/deployment.md's incident log) - the pipeline never automatically
retries a "failed" article, so without this script they'd stay stuck forever even
after the underlying bug was fixed.

Deliberately batched (--limit), not run against the whole backlog at once: resetting
all of them in one go would itself exhaust a full day's AI provider quota on historical
debris, starving genuinely new articles. Re-run periodically (e.g. once a day) until
the backlog clears.

Usage:
    python -m scripts.reset_stale_failed_articles --limit 50
    python -m scripts.reset_stale_failed_articles --limit 50 --dry-run
"""

import argparse

from app import create_app
from app.extensions import db
from app.models import Article


def reset_stale_failed_articles(limit: int, dry_run: bool = False) -> int:
    articles = (
        Article.query.filter_by(summary_status="failed")
        .order_by(Article.published_at.asc())
        .limit(limit)
        .all()
    )

    for article in articles:
        print(f"{article.id}: {article.title!r} (published {article.published_at})")

    if dry_run:
        print(f"Dry run - would reset {len(articles)} article(s). No changes made.")
        return len(articles)

    for article in articles:
        article.summary_status = "pending"
    db.session.commit()

    print(f"Reset {len(articles)} article(s) from 'failed' to 'pending'.")
    return len(articles)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of failed articles to reset in this run (default: 50).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be reset without actually changing anything.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    app = create_app()
    with app.app_context():
        reset_stale_failed_articles(limit=args.limit, dry_run=args.dry_run)
