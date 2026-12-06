# TechDigest production monitor

An independent Cloudflare Worker that checks, every 30 minutes, whether TechDigest's
production ingestion/summarization pipeline is actually working — not by re-running it,
only by reading the real database state it leaves behind. It runs on a separate platform
from GitHub Actions (which runs the pipeline itself) on purpose: if GitHub Actions had a
platform-wide outage, a monitor running there too would go dark along with the thing it's
supposed to be watching.

Checks (see `src/health.ts`), thresholds calibrated against `docs/deployment.md`'s
measured real-world ingestion cadence, not the nominal 15-minute schedule:

- Last completed ingestion job older than 24h
- Oldest still-pending article older than 48h (survives one full quota-exhausted day
  without a false alarm)
- More processing failures than successes in the trailing 24h
- Pending backlog strictly growing across 3 consecutive checks (remembered in Workers KV)

On any failed check, posts a message to a Slack webhook.

## One-time setup

1. **Create the read-only database role** (run once, from `backend/`, with the venv
   active): `python -m scripts.create_monitor_role`. This creates `techdigest_monitor`
   on Neon with `SELECT`-only access — this Worker never holds the same read-write
   credential the main app uses.

2. **Create a Cloudflare account** (free) at cloudflare.com, then install and log in to
   Wrangler:
   ```
   npm install
   npx wrangler login
   ```

3. **Create the KV namespace** this Worker remembers backlog history in:
   ```
   npx wrangler kv namespace create BACKLOG_HISTORY
   ```
   Copy the `id` it prints into `wrangler.toml`'s `[[kv_namespaces]]` block, replacing
   the placeholder.

4. **Set the two secrets** (never committed - these live in Cloudflare, not in this repo):
   ```
   npx wrangler secret put DATABASE_URL
   ```
   Paste the `techdigest_monitor` role's connection string (host/db name match the main
   app's Neon project - see `docs/deployment.md`).
   ```
   npx wrangler secret put SLACK_WEBHOOK_URL
   ```
   Paste a Slack incoming-webhook URL for whichever channel should receive alerts.

5. **Deploy**:
   ```
   npm run deploy
   ```

## Local development

Copy `.dev.vars.example` to `.dev.vars`, fill in real values, then `npm run dev` runs the
Worker locally (Wrangler's dev mode) without needing a real Cron trigger to fire - you can
invoke the scheduled handler manually via Wrangler's local dashboard.

## Testing

`npm test` runs `tests/health.test.ts` - the only logic in this Worker worth real test
coverage is `evaluateHealth`/`nextBacklogHistory` in `src/health.ts`, deliberately written
with no Cloudflare Workers or database-driver dependency so it runs under plain Vitest,
the same testing tool already used for the frontend.
