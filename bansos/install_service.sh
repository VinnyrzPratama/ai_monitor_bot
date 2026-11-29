#!/usr/bin/env bash
# Pasang Bansos Token Bot sebagai systemd USER service (tanpa sudo).
# Efek: bot jalan otomatis di background, nyala lagi kalau crash/reboot,
#       dan tidak butuh terminal/SSH dibuka selama VM menyala.
set -euo pipefail

BOT_DIR="$HOME/bansos"
SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE="$SERVICE_DIR/bansos-bot.service"

# Cari interpreter Python yang punya modul telegram (ptb v22+).
find_python() {
    for cand in \
        "$HOME/.hermes/installs/"*/environments/*/venv/bin/python3 \
        "$HOME/.local/bin/python3" \
        /usr/local/bin/python3 \
        /usr/bin/python3; do
        for p in $cand; do
            if [ -x "$p" ] && "$p" -c "import telegram" >/dev/null 2>&1; then
                echo "$p"
                return 0
            fi
        done
    done
    return 1
}

PYTHON="$(find_python)" || {
    echo "ERROR: tidak menemukan Python dengan modul 'telegram'."
    echo "Install dulu:  pip install python-telegram-bot"
    exit 1
}
echo "Menggunakan Python: $PYTHON"

mkdir -p "$SERVICE_DIR"

cat > "$SERVICE" <<EOF
[Unit]
Description=Bansos Token Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$BOT_DIR
ExecStart=$PYTHON $BOT_DIR/bansos_token_bot.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now bansos-bot.service

# Linger: biar service tetap jalan walau tidak ada sesi login (SSH/terminal) terbuka.
loginctl enable-linger "$USER" 2>/dev/null || true

echo ""
echo "Status:"
systemctl --user --no-pager status bansos-bot.service --lines=8 || true
echo ""
echo "Lihat log:  journalctl --user -u bansos-bot -f"
echo "Stop:       systemctl --user stop bansos-bot"
echo "Hidupkan:   systemctl --user start bansos-bot"
echo "Hapus:      systemctl --user disable --now bansos-bot && rm $SERVICE"