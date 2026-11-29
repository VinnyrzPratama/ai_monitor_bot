#!/usr/bin/env python3
"""
Pantauan harga OpenRouter 24 jam / tanpa jadwal tetap.
- Cek harga setiap INTERVAL menit (default 15).
- Kalau ada perubahan (baru / naik / turun / dihapus), kirim notifikasi.
- Catat log ke file 24jpmonitor.log.
"""
import subprocess
import time
import os
import sys

INTERVAL_MIN = 15          # cek setiap 15 menit
PYTHON = "/home/vinnyrz/.hermes/installs/53e3d3cad46166bd/environments/02c71f3864064c5e933e3cf45d5c6a44/venv/bin/python3"
Cek = "/home/vinnyrz/pantau/cek.py"
LOG = "/home/vinnyrz/pantau/monitor24.log"
BOT_TOKEN = open("/home/vinnyrz/.hermes/.env").read().split("TELEGRAM_BOT_TOKEN=")[1].strip().splitlines()[0]

def send_telegram(text):
    # kirim ringkas ke Telegram (sama mekanisme ajak.sh)
    import urllib.request, json
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = json.dumps({"chat_id": "6140185881", "text": text}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=payload, headers={"Content-Type":"application/json"}), timeout=30)
        return True
    except Exception as e:
        return False

def run_check():
    return subprocess.run([PYTHON, Cek], capture_output=True, text=True, timeout=120).stdout

def main():
    print(f"[{time.strftime('%d/%m/%Y %H:%M WIB')}] Monitor 24jam mulai (interval {INTERVAL_MIN}menit)", flush=True)
    with open(LOG, "a") as log:
        log.write(f"=== MONITOR MULAI {time.strftime('%d/%m/%Y %H:%M:%S WIB')} ===\n")
        log.flush()
        while True:
            out = run_check()
            if out.strip():
                # cek ada yang berubah (naik/turun/baru/dihapus)
                changed = [l for l in out.splitlines() if any(k in l for k in ("Harga naik","Harga turun","MODEL BARU","HARGA BERUBAH","dihapus"))]
                if changed:
                    body = "\n".join(changed)
                    title = f"PAIR 24jam — {time.strftime('%d/%m/%Y %H:%M WIB')}"
                    send_telegram(f"[{time.strftime('%d/%m/%Y %H:%M WIB')}]\n{body}")
                    print(f"PAIRED: {body}", flush=True)
                    log.write(f"PAIR [{time.strftime('%d/%m/%Y %H:%M WIB')}]\n{body}\n", flush=True)
                else:
                    print(f"[cek] tanpa perubahan: {out.splitlines()[0] if out.splitlines() else ''}", flush=True)
            else:
                print("[cek] kosong (tidak ada perubahan)", flush=True)
            time.sleep(INTERVAL_MIN * 60)

if __name__ == "__main__":
    main()
