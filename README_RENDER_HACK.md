# Render Free Keep-Alive Hack — ai_monitor_bot

Goal: keep the Telegram bot online 24/7 on Render's **free** tier, without paying.

## How the hack works

Render free web services spin down after ~15 minutes with no **inbound**
traffic. A polling bot only makes **outbound** calls to Telegram, so Render
thinks it is idle and kills it.

This patch adds a tiny HTTP server inside the bot process:

- `GET /healthz` (also `/` and `/health`) on `$PORT` — returns
  `{"status":"ok","bot":"ai_monitor_bot"}`
- **UptimeRobot (free)** pings that URL every 5 minutes — inbound traffic,
  resets Render's 15-minute idle timer.
- The bot also **self-pings** its own public URL every 10 minutes
  (`RENDER_EXTERNAL_URL`, set automatically by Render) as a backup.
- The bot itself stays on **long-polling** — no rewrite to webhooks, all
  commands work as before.

Two pings, either one alone is enough. If both stop for 15 minutes, Render
sleeps the service again — that's the limit of the free hack.

## What changed in this package

| File | Change |
|---|---|
| `ai_monitor_bot.py` | Added health server + self-ping thread (stdlib only, no new dep). Token now read from `TELEGRAM_BOT_TOKEN` env var first. Fixed `main()` calling `application.initialize()` without awaiting it. Guarded `job_queue is None` instead of crashing. |
| `deploy/render/requirements.txt` | `python-telegram-bot[job-queue]==22.8` — the plain package has no JobQueue, so the 2-minute periodic check would crash on startup. |
| `deploy/render/Dockerfile` | Removed `COPY ai_monitor.db` (file isn't in the repo, build would fail) and removed the hardcoded token. Build context is the repo root. |
| `deploy/render/render.yaml` | Removed the hardcoded token + token in `startCommand`. `TELEGRAM_BOT_TOKEN` is now `sync: false` (Render secret, set in the dashboard, never in git). Added `dockerfilePath`, `dockerContext: .`, `healthCheckPath: /healthz`. |

Files not in this package are unchanged — copy only these files over your
repo, or copy the whole folder contents into the repo root.

## Step 0 — Revoke the old token FIRST (do not skip)

The old token was committed in plain text to a **public** GitHub repo.
Anyone who saw it can control the bot.

1. Telegram → `@BotFather` → `/mybots` → pick the bot → `API Token` →
   `Revoke current token`
2. Copy the **new** token. You will paste it into Render, never into git.
3. After deploying, also rewrite git history / or at least push the cleaned
   files — the old token will still be visible in old commits until history
   is rewritten. Revoking makes the old token useless, which is the part
   that matters.

## Step 1 — Push these files to GitHub

From your repo root (`VinnyrzPratama/ai_monitor_bot`):

```bash
cp <this-folder>/ai_monitor_bot.py .
cp <this-folder>/deploy/render/Dockerfile deploy/render/Dockerfile
cp <this-folder>/deploy/render/render.yaml deploy/render/render.yaml
cp <this-folder>/deploy/render/requirements.txt deploy/render/requirements.txt
git add ai_monitor_bot.py deploy/render/
git status   # check: no token, no ai_monitor.db in the list
git commit -m "Render free keep-alive: health endpoint + self-ping, token via env"
git push
```

Verify on GitHub: open `deploy/render/render.yaml` in the browser — it must
contain `sync: false` under `TELEGRAM_BOT_TOKEN` and **no token value**.

## Step 2 — Deploy on Render (Blueprint, recommended)

1. Go to https://dashboard.render.com → **New +** → **Blueprint**
2. Connect repo `VinnyrzPratama/ai_monitor_bot`, branch `main`
3. Blueprint path: `deploy/render/render.yaml`
4. Render will ask for `TELEGRAM_BOT_TOKEN` — paste the **new** token
   from BotFather. Mark it as a secret if asked.
5. Plan: **Free**. Region: Singapore (closest to Indonesia).
6. Deploy. Watch the logs — you should see:
   ```
   Health server listening on 0.0.0.0:10000 (/healthz)
   ```
   (port number is Render's `$PORT`, it varies)
7. Copy the service URL, e.g. `https://ai-monitor-bot-xxxx.onrender.com`

If you already have a service from the old `render.yaml`, delete it first
and recreate from the Blueprint — the old service has the old token baked
in and the wrong Docker context. Runtime type cannot be changed in place.

Manual alternative (not recommended): New → Web Service → Docker,
Dockerfile path `./deploy/render/Dockerfile`, **Docker context `.`** (repo
root, not `deploy/render`), set `TELEGRAM_BOT_TOKEN` as an env var secret.

## Step 3 — UptimeRobot (free, the part that keeps it awake)

1. Sign up at https://uptimerobot.com (free plan: 50 monitors, 5-min interval)
2. **Add New Monitor**
   - Monitor Type: `HTTP(s)`
   - Friendly Name: `ai-monitor-bot`
   - URL: `https://ai-monitor-bot-xxxx.onrender.com/healthz`
     (your real Render URL from Step 2)
   - Monitoring Interval: `5 Minutes`
3. Save. Status should turn **Up** within a few minutes.
4. Optional: in UptimeRobot → Alert Contacts, add your Telegram/email so
   you get notified if it goes down.

That's it — UptimeRobot hitting `/healthz` every 5 min is the inbound
traffic that stops Render sleeping the bot.

## Step 4 — Verify it actually stays up

1. In Telegram, send `/start` to the bot — it should reply.
2. Wait 30 minutes, send `/models` again — it should still reply
   instantly, not after a ~1 minute cold start.
3. In Render → Logs, you should see a `Self-ping ... -> 200` line every
   10 minutes.
4. In UptimeRobot, uptime should stay 100% and response time ~100-300ms.
5. Leave it overnight, check `/stats` in the morning.

## Honest limits of this hack

- **Not guaranteed.** Render can change the free tier, restart the service
  at any time, or throttle pings. If UptimeRobot + self-ping both miss for
  15 min, it sleeps. First message after sleep waits ~1 min for a cold start.
- **750 free instance hours/month per workspace.** One service running
  24/7 = ~720h/month, so it just fits. A second free service would exceed it.
- **SQLite is wiped on restart/redeploy.** Render free has no persistent
  disk. Your model list / price history resets when the service restarts.
  The bot recreates an empty DB and re-seeds from demo data. Accept this on
  free, or move to a paid plan / VPS later.
- **Still demo data.** This patch does not fix the bot's real-data problem:
  prices are random demo values and the OpenRouter price extractor returns 0.
  That is the next fix, separate from uptime.
- **`/add` is still broken** (text handler never calls the add flow).
  Also a known bug, separate from uptime.

## When to stop using the hack

If the bot sleeps more than once a week, or the DB resets annoy you, upgrade
the same service to **Render Starter $7/mo** (never sleeps, no hack needed)
or move to a **Rp50k/mo VPS** (all 3 bots, persistent disk). The code in
this package works unchanged on both — just turn off UptimeRobot.

## Tested here

- `python -m py_compile` — ok
- Health server in isolation: `GET /` → 200, `GET /healthz` → 200
  `{"status":"ok","bot":"ai_monitor_bot"}`, `GET /nope` → 404
- Deps install: `python-telegram-bot[job-queue]==22.8` installs, JobQueue present
- DB creation on startup: `ai_monitor.db` created (24KB)
- **Not tested here:** full Telegram polling (this VM's egress proxy
  blocks/times out `api.telegram.org`, and the test token was a dummy), and
  the Docker build (no Docker in this VM). Render's build log is the real
  test for those — if the build fails, paste the log back here.
