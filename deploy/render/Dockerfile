FROM python:3.11-slim

WORKDIR /app

# requirements.txt lives next to this Dockerfile (deploy/render/)
COPY deploy/render/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy bot files from repo root (build context is repo root, see render.yaml)
COPY ai_monitor_bot.py .
COPY config.json .
# NOTE: ai_monitor.db is NOT copied on purpose — it does not exist in the
# repo, and on Render free the filesystem is ephemeral anyway (lost on
# restart/redeploy). The bot creates a fresh DB on first run.

# Token comes from the TELEGRAM_BOT_TOKEN env var (Render secret).
# NEVER hardcode it here — the old token was public on GitHub.
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

# Bot runs long-polling + a tiny health server on $PORT (/healthz)
# so Render / UptimeRobot pings count as inbound traffic.
CMD ["python3", "ai_monitor_bot.py"]
