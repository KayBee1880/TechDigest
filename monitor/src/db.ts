import { neon } from '@neondatabase/serverless'
import type { HealthSnapshot } from './health'

export async function fetchSnapshot(databaseUrl: string): Promise<HealthSnapshot> {
  const sql = neon(databaseUrl)

  const [ingestionRows, pendingRows, failureRows, successRows, backlogRows] = await Promise.all([
    sql`SELECT MAX(finished_at) AS value FROM ingestion_jobs WHERE status = 'completed'`,
    sql`SELECT MIN(published_at) AS value FROM articles WHERE summary_status = 'pending'`,
    sql`SELECT COUNT(*) AS value FROM processing_failures WHERE occurred_at > now() - interval '24 hours'`,
    sql`SELECT COUNT(*) AS value FROM articles WHERE summary_status = 'completed' AND updated_at > now() - interval '24 hours'`,
    sql`SELECT COUNT(*) AS value FROM articles WHERE summary_status = 'pending'`,
  ])

  return {
    lastCompletedIngestionAt: ingestionRows[0]?.value ? new Date(ingestionRows[0].value as string) : null,
    oldestPendingArticleAt: pendingRows[0]?.value ? new Date(pendingRows[0].value as string) : null,
    recentFailures: Number(failureRows[0]?.value ?? 0),
    recentSuccesses: Number(successRows[0]?.value ?? 0),
    pendingBacklogCount: Number(backlogRows[0]?.value ?? 0),
  }
}
