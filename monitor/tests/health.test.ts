import { describe, expect, it } from 'vitest'
import { evaluateHealth, nextBacklogHistory, type HealthSnapshot } from '../src/health'

const NOW = new Date('2026-12-06T12:00:00Z')

function hoursAgo(hours: number): Date {
  return new Date(NOW.getTime() - hours * 60 * 60 * 1000)
}

function healthySnapshot(overrides: Partial<HealthSnapshot> = {}): HealthSnapshot {
  return {
    lastCompletedIngestionAt: hoursAgo(1),
    oldestPendingArticleAt: null,
    recentFailures: 0,
    recentSuccesses: 5,
    pendingBacklogCount: 3,
    ...overrides,
  }
}

describe('evaluateHealth', () => {
  it('reports nothing wrong for a fully healthy snapshot', () => {
    const issues = evaluateHealth(healthySnapshot(), { counts: [] }, NOW)

    expect(issues).toEqual([])
  })

  it('flags ingestion that has never completed at all', () => {
    const issues = evaluateHealth(
      healthySnapshot({ lastCompletedIngestionAt: null }),
      { counts: [] },
      NOW,
    )

    expect(issues).toContainEqual(
      expect.objectContaining({ check: 'ingestion', detail: expect.stringContaining('completed') }),
    )
  })

  it('flags ingestion staler than the threshold, not a run within the measured p90 gap', () => {
    const withinNormalVariance = evaluateHealth(
      healthySnapshot({ lastCompletedIngestionAt: hoursAgo(5) }),
      { counts: [] },
      NOW,
    )
    const genuinelyStale = evaluateHealth(
      healthySnapshot({ lastCompletedIngestionAt: hoursAgo(25) }),
      { counts: [] },
      NOW,
    )

    expect(withinNormalVariance).toEqual([])
    expect(genuinelyStale).toContainEqual(expect.objectContaining({ check: 'ingestion' }))
  })

  it('does not flag a pending article when there are none at all', () => {
    const issues = evaluateHealth(
      healthySnapshot({ oldestPendingArticleAt: null }),
      { counts: [] },
      NOW,
    )

    expect(issues).toEqual([])
  })

  it('tolerates a pending article surviving a full quota-exhausted day, but not longer', () => {
    const toleratedWait = evaluateHealth(
      healthySnapshot({ oldestPendingArticleAt: hoursAgo(30) }),
      { counts: [] },
      NOW,
    )
    const genuineStall = evaluateHealth(
      healthySnapshot({ oldestPendingArticleAt: hoursAgo(49) }),
      { counts: [] },
      NOW,
    )

    expect(toleratedWait).toEqual([])
    expect(genuineStall).toContainEqual(expect.objectContaining({ check: 'pending-article' }))
  })

  it('flags more recent failures than successes', () => {
    const issues = evaluateHealth(
      healthySnapshot({ recentFailures: 6, recentSuccesses: 2 }),
      { counts: [] },
      NOW,
    )

    expect(issues).toContainEqual(expect.objectContaining({ check: 'failure-rate' }))
  })

  it('does not flag equal or more successes than failures', () => {
    const issues = evaluateHealth(
      healthySnapshot({ recentFailures: 3, recentSuccesses: 3 }),
      { counts: [] },
      NOW,
    )

    expect(issues).toEqual([])
  })

  it('flags a backlog that has grown for three consecutive checks', () => {
    const issues = evaluateHealth(
      healthySnapshot({ pendingBacklogCount: 12 }),
      { counts: [5, 8] },
      NOW,
    )

    expect(issues).toContainEqual(expect.objectContaining({ check: 'backlog-trend' }))
  })

  it('does not flag a backlog with fewer than three data points yet', () => {
    const issues = evaluateHealth(
      healthySnapshot({ pendingBacklogCount: 12 }),
      { counts: [8] },
      NOW,
    )

    expect(issues).toEqual([])
  })

  it('does not flag a backlog that shrank or held steady at any point', () => {
    const issues = evaluateHealth(
      healthySnapshot({ pendingBacklogCount: 9 }),
      { counts: [5, 10] },
      NOW,
    )

    expect(issues).toEqual([])
  })
})

describe('nextBacklogHistory', () => {
  it('appends the current count and keeps only the most recent three', () => {
    const result = nextBacklogHistory({ counts: [1, 2, 3] }, 4)

    expect(result.counts).toEqual([2, 3, 4])
  })

  it('builds up from an empty history', () => {
    const result = nextBacklogHistory({ counts: [] }, 7)

    expect(result.counts).toEqual([7])
  })
})
