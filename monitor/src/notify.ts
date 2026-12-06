import type { HealthIssue, HealthSnapshot } from './health'

export async function notifySlack(
  webhookUrl: string,
  issues: HealthIssue[],
  snapshot: HealthSnapshot,
): Promise<void> {
  const lines = issues.map((issue) => `• *${issue.check}*: ${issue.detail}`)
  const text = [
    ':rotating_light: *TechDigest production health check failed*',
    ...lines,
    '',
    `Pending backlog: ${snapshot.pendingBacklogCount}`,
  ].join('\n')

  const response = await fetch(webhookUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  })

  if (!response.ok) {
    throw new Error(`Slack webhook returned ${response.status}`)
  }
}
