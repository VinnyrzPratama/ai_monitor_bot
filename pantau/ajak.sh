#!/bin/bash
#
# ajak.sh - Notifikasi digest hari ini
#
# Alur:
#   1. Jalankan `python3 cek.py` -> dapatkan ringkasan + data QA
#   2. Rahasiakan format (box / separator)
#   3. Kirim ke Telegram via Bot API ke chat_id yang ditentukan
#
# Penggunaan:
#   ./ajak.sh                # kirim ke chat_id default
#   CHAT_ID=123456 ./ajak.sh # kirim ke chat ID lain
#
# Catatan:
#   Bot token dibaca dari ~/.hermes/.env (var TELEGRAM_BOT_TOKEN).
#   Chat ID default: 6140185881 (user yang terdaftar dalam sesi Telegram).
#

set -u

# ── Konfigurasi ──────────────────────────────────────────────
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR" || exit 1

CHAT_ID="${CHAT_ID:-6140185881}"

# Lokasi file .env (fallback ke ~/.hermes/.env)
ENV_FILE="${HERMES_HOME:-$HOME/.hermes}/.env"

# Baca bot token dari .env — hindari `export` karena token mengandung
# karakter khusus (: dan *) yang merusak shell expansion.
BOT_TOKEN=""
if [ -f "$ENV_FILE" ]; then
  line=$(grep -E '^TELEGRAM_BOT_TOKEN=' "$ENV_FILE" | head -1)
  if [ -n "$line" ]; then
    BOT_TOKEN="${line#TELEGRAM_BOT_TOKEN=}"
    BOT_TOKEN="${BOT_TOKEN#=}"
    # Hapus spasi di awal/akhir
    BOT_TOKEN="$(echo "$BOT_TOKEN" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
  fi
fi

# Bot API base
TELEGRAM_API="https://api.telegram.org/bot${BOT_TOKEN}/sendMessage"

# ── Ambil data dari cek.py ───────────────────────────────────
SUMMARY=""
for i in 1 2 3; do
  SUMMARY="$(python3 cek.py 2>/dev/null)" && break
  [ "$i" -lt 3 ] && sleep 20
done
if [ -z "$SUMMARY" ]; then
  echo "✗ gagal ambil data dari cek.py (3x percobaan)" >&2
  exit 1
fi

# ── Filter data mentah (QA) ────────────────────────────────
QA_FILE="qa_riwayat.json"
if [ -f "$QA_FILE" ]; then
  QA_DATA="$(cat "$QA_FILE")"
else
  QA_DATA="[]"
fi

# ── Format notifikasi ────────────────────────────────────────
# Ambil jumlah data dari ringkasan
TOTAL=$(echo "$SUMMARY" | grep -o 'Total model: [0-9]*' | grep -o '[0-9]*' | head -1)
PAID=$(echo "$SUMMARY" | grep -o 'Sticky(stabil): [0-9]*' | grep -o '[0-9]*' | head -1)
FREE=$(echo "$SUMMARY" | grep -o 'Gratis: [0-9]*' | grep -o '[0-9]*' | head -1)

# Ambil top model dari ringkasan
TOP10=$(echo "$SUMMARY" | awk '/^MODEL /{p=1; next} p && /^$/{exit} p{print}' | head -10 | sed 's/^/  /')

NOTIF=$(cat <<EOF
╔══════════════════════════════════════════════╗
║  Daily Model Digest — OpenRouter             ║
╠══════════════════════════════════════════════╣
║  Waktu        : $(date '+%d/%m/%Y %H:%M WIB')        ║
║  Total model  : ${TOTAL}                 ║
║  Stabil (paid): ${PAID}                 ║
║  Gratis       : ${FREE}                 ║
╠══════════════════════════════════════════════╣
║  DATA (ringkasan)                            ║
║  $(echo "$SUMMARY" | head -3 | tail -1 | sed 's/^/  /')║
╠══════════════════════════════════════════════╣
║  Top 10 model (berbayar)                     ║
║  ${TOP10}║
╚══════════════════════════════════════════════╝
EOF
)

# Kirim ke Telegram
if [ -n "$BOT_TOKEN" ]; then
  RESPONSE="$(curl -s -X POST "$TELEGRAM_API" \
    -H "Content-Type: application/json" \
    -d "{\"chat_id\":\"$CHAT_ID\",\"text\":\"$NOTIF\"}" 2>/dev/null)"
  if echo "$RESPONSE" | grep -q '"ok":true'; then
    echo "✓ notifikasi terkirim ke ${CHAT_ID}"
  else
    echo "✗ gagal kirim: $(echo "$RESPONSE" | head -1)" >&2
    exit 1
  fi
else
  echo "INFO: Bot token tidak ditemukan, notifikasi dilewati."
  echo "-----"
  echo "$NOTIF"
  echo "-----"
fi
