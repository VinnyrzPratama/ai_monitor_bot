FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy bot files (hanya yang dibutuhkan runtime)
COPY ai_monitor_bot.py .
COPY ai_monitor.db .
COPY config.json .

# Token dikasih lewat ENV, nggak hardcode di cmd
ENV TELEGRAM_BOT_TOKEN=9181719618:AAEKGG33RLtaQsgO5ObIR4oJ3TFhNL_x1xE
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

# Bot pakai long-polling, gak butuh port/HTTPS (render internal)
CMD ["sh", "-c", "python3 ai_monitor_bot.py \"$TELEGRAM_BOT_TOKEN\""]
