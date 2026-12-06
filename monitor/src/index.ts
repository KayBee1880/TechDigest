import { fetchSnapshot } from './db'
import { evaluateHealth, nextBacklogHistory, type BacklogHistory } from './health'
import { notifySlack } from './notify'

export interface Env {
  DATABASE_URL: string
  SLACK_WEBHOOK_URL: string
  BACKLOG_HISTORY: KVNamespace
}

const HISTORY_KEY = 'backlog-history'

async function runCheck(env: Env): Promise<void> {
  const snapshot = await fetchSnapshot(env.DATABASE_URL)

  const historyRaw = await env.BACKLOG_HISTORY.get(HISTORY_KEY)
  const history: BacklogHistory = historyRaw ? JSON.parse(historyRaw) : { counts: [] }

  const issues = evaluateHealth(snapshot, history)

  await env.BACKLOG_HISTORY.put(
    HISTORY_KEY,
    JSON.stringify(nextBacklogHistory(history, snapshot.pendingBacklogCount)),
  )

  if (issues.length > 0) {
    await notifySlack(env.SLACK_WEBHOOK_URL, issues, snapshot)
  }
}

export default {
  async scheduled(_event: ScheduledController, env: Env, ctx: ExecutionContext) {
    ctx.waitUntil(runCheck(env))
  },
} satisfies ExportedHandler<Env>
