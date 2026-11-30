# Railway Deploy — ai_monitor_bot (no card)

Render asked for a card, so we switch to Railway. Railway trial needs no
card to start.

## What Railway gives you (free)

- New accounts: **$5 one-time trial credit**, expires after 30 days or
  when spent, then the Free plan includes **$1/month credit**.
- Trial compute: 1 GB RAM + shared vCPU, up to 5 services per project.
- A polling bot stays awake on Railway while it has credit — unlike
  Render free, it does not spin down after 15 minutes of no inbound
  traffic. The health server in this bot (`/healthz` on `$PORT`) is
  still useful for UptimeRobot monitoring, but it is not what keeps
  Railway awake.

## Honest limits

- **$5 will not last forever.** A tiny idle bot uses mostly memory
  (~512 MB = about $5/month at Railway's rates), so expect roughly
  3-4 weeks on the trial, then it stops when the $1/month free credit
  runs out. This is a test / short-term home, not permanent free 24/7.
- **Limited Trial warning:** if your Railway account is on Limited
  Trial, outbound network can be restricted and calls to the Telegram
  Bot API can fail. Fix: connect / verify with GitHub in Railway
  (it asks during signup), then check the logs after deploy.
- **SQLite is still ephemeral.** Railway's filesystem does not persist
  across redeploys unless you add a Volume. The bot recreates an empty
  DB on first run, same as on Render free.
- **Still demo data + /add broken** — same as before, separate fixes.

If it stops after the trial, the next step is Hobby $5/mo (needs a card)
or the Rp50k/mo VPS — same code works on both, just turn off Railway.

## Files in this pack (copy to repo root)

| File | Why |
|---|---|
| `ai_monitor_bot.py` | Same patched bot as the Render pack: health server + self-ping, token from env |
| `config.json` | Bot config, unchanged |
| `requirements.txt` | **Must be in repo root** — Railway reads this automatically |
| `Procfile` | `worker: python ai_monitor_bot.py` |
| `railway.json` | Start command + restart on failure, max 10 retries |
| `runtime.txt` | `python-3.11` |
| `.railwayignore` | Skip DB/log/cache and the big pantau history files |

The `deploy/render/` files from the Render pack can stay in the repo —
they do not affect Railway.

## Step 1 — Push these files

```bash
cd ~/ai_monitor_bot
# unzip this pack into the repo root, overwriting ai_monitor_bot.py / config.json
unzip -o /tmp/ai_monitor_bot_railway.zip
git status
# expect: requirements.txt, Procfile, railway.json, runtime.txt,
# .railwayignore as new files, ai_monitor_bot.py modified (if not already pushed)
git add requirements.txt Procfile railway.json runtime.txt .railwayignore ai_monitor_bot.py config.json README_RAILWAY.md
git commit -m "Railway deploy: root requirements + Procfile, no card"
git push
```

## Step 2 — Create the Railway project

1. Go to https://railway.app — **Login with GitHub**
   (use the same GitHub account as the repo — this also verifies you
   and avoids the Limited Trial network restriction)
2. Check what credits Railway shows you on signup — it should show
   the $5 trial.
3. **New Project → Deploy from GitHub repo**
4. Pick `VinnyrzPratama/ai_monitor_bot`, branch `main`
5. Railway auto-detects Python from `requirements.txt`. No Dockerfile needed.
6. If it asks for a Start Command, set: `python ai_monitor_bot.py`
   (Procfile / railway.json already set this, so it should be filled in)

## Step 3 — Add the token (secret, never in git)

1. In the Railway service → **Variables** → **New Variable**
2. Key: `TELEGRAM_BOT_TOKEN`
   Value: your **new** token from @BotFather (the one you just revoked to)
3. Optional, also add: `PYTHONUNBUFFERED=1`
4. Railway redeploys automatically when you save a variable.

Do NOT put the token in any file. If Railway asks for a public domain,
you do not need one for a polling bot — only generate one
(Settings → Networking → Generate Domain) if you want UptimeRobot to
ping `https://<your-app>.up.railway.app/healthz` for monitoring.

## Step 4 — Verify

1. Railway → Deployments → View Logs. Look for:
   ```
   Health server listening on 0.0.0.0:... (/healthz)
   ```
   and no `401 Unauthorized` / `Network Retry Loop` errors.
   `401` = wrong / old token. `Network` errors on a fresh account =
   Limited Trial — verify GitHub and redeploy.
2. In Telegram, send `/start` to the bot — it should reply.
3. Wait 30 minutes, send `/models` again — it should still reply.
4. Check Railway → Usage — watch how fast the $5 trial is burning.
   If it is gone in a few days, the bot is using more CPU/RAM than
   expected — tell me and we will tune it.

## Step 5 — Optional: UptimeRobot monitoring

Same as before, free at uptimerobot.com, monitor every 5 min:
`https://<your-app>.up.railway.app/healthz`
— only if you generated a Railway domain. This is monitoring only;
Railway does not need the pings to stay awake.

## Tested here

- Files compile: `python -m py_compile ai_monitor_bot.py` — ok
- Health server: `GET /healthz` → 200 in isolation (same code as Render pack)
- **Not tested here:** Railway build / Telegram polling (no Railway
  account here, and this VM's proxy blocks api.telegram.org).
  Railway's deploy log is the real test — paste it back if it fails.
