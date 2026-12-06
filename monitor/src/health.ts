// Pure health-evaluation logic, deliberately free of any Cloudflare Workers or
// database-driver dependency - the only part of this project worth real test
// coverage, and it's testable with plain Vitest because of that.

export interface HealthSnapshot {
  lastCompletedIngestionAt: Date | null
  oldestPendingArticleAt: Date | null
  recentFailures: number
  recentSuccesses: number
  pendingBacklogCount: number
}

export interface BacklogHistory {
  counts: number[]
}

export interface HealthIssue {
  check: string
  detail: string
}

// Thresholds are calibrated against docs/deployment.md's measured reality (299 real
// runs: median gap ~2.3h, p90 ~5h, worst observed ~45h) - not the nominal "every 15
// minutes" schedule, which GitHub treats as a request, not a promise.
const INGESTION_STALE_HOURS = 24
const PENDING_ARTICLE_STALE_HOURS = 48
const BACKLOG_HISTORY_LENGTH = 3

export function evaluateHealth(
  snapshot: HealthSnapshot,
  history: BacklogHistory,
  now: Date = new Date(),
): HealthIssue[] {
  const issues: HealthIssue[] = []

  if (snapshot.lastCompletedIngestionAt === null) {
    issues.push({ check: 'ingestion', detail: 'No ingestion job has ever completed.' })
  } else {
    const hoursSince = hoursBetween(snapshot.lastCompletedIngestionAt, now)
    if (hoursSince > INGESTION_STALE_HOURS) {
      issues.push({
        check: 'ingestion',
        detail: `Last completed ingestion was ${hoursSince.toFixed(1)}h ago (threshold: ${INGESTION_STALE_HOURS}h).`,
      })
    }
  }

  if (snapshot.oldestPendingArticleAt !== null) {
    const hoursWaiting = hoursBetween(snapshot.oldestPendingArticleAt, now)
    if (hoursWaiting > PENDING_ARTICLE_STALE_HOURS) {
      issues.push({
        check: 'pending-article',
        detail: `Oldest pending article has waited ${hoursWaiting.toFixed(1)}h (threshold: ${PENDING_ARTICLE_STALE_HOURS}h).`,
      })
    }
  }

  if (snapshot.recentFailures > snapshot.recentSuccesses) {
    issues.push({
      check: 'failure-rate',
      detail: `${snapshot.recentFailures} failure(s) vs ${snapshot.recentSuccesses} success(es) in the last 24h.`,
    })
  }

  const trend = [...history.counts, snapshot.pendingBacklogCount].slice(-BACKLOG_HISTORY_LENGTH)
  if (trend.length === BACKLOG_HISTORY_LENGTH && isStrictlyIncreasing(trend)) {
    issues.push({
      check: 'backlog-trend',
      detail: `Pending backlog has grown for ${BACKLOG_HISTORY_LENGTH} consecutive checks: ${trend.join(' -> ')}.`,
    })
  }

  return issues
}

export function nextBacklogHistory(history: BacklogHistory, currentCount: number): BacklogHistory {
  return { counts: [...history.counts, currentCount].slice(-BACKLOG_HISTORY_LENGTH) }
}

function hoursBetween(earlier: Date, later: Date): number {
  return (later.getTime() - earlier.getTime()) / (1000 * 60 * 60)
}

function isStrictlyIncreasing(values: number[]): boolean {
  return values.every((value, index) => index === 0 || value > values[index - 1])
}
