#!/usr/bin/env python3
"""
Model Health Check - OpenRouter Digest
Terus-terus (24 jam):
  - Cek token OpenRouter (Bearer) — valid/invalid tiap eksekusi
  - Cek model gratis (free) & endpoint bebas: openrouter/free, freemodel-dev
  - Harga per juta token (prompt / completion / image / audio)
  - Simpan riwayat setiap eksekusi
  - Deteksi harga naik/turun + model baru / yang dihapus
  - Output ringkasan siap dimasukkan ke notifikasi

Jalankan tiap 3 jam (cron):
  0 */3 * * * cd ~/pantau && /home/vinnyrz/.hermes/hermes-agent/.hermes/bin/python3 cek.py | ./ajak.sh

Jalankan 24 jam tanpa jadwal (background):
  nohup python3 ~/pantau/monitor_anak.py >> ~/pantau/monitor24.log 2>&1 &

Catatan:
  - Token: ~OPENROUTER_API_KEY di ~/.hermes/.env (Bearer). Kalau kosong, token check
    dilewati (status=SKIP) dan tetap cek model gratis.
  - Free API: cek endpoint `openrouter/free`, `freemodel-dev`, model bebas (:free suffix).
"""

import json
import os
import re
import sys
import urllib.request
import urllib.error
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.expanduser("~/.hermes/.env")
HISTORY_FILE = os.path.join(HERE, "riwayat.json")
SNAPSHOT_KEY = "snapshots"
METADATA_KEY = "metadata"

PRICE_PER_MILLION = 1_000_000

# Model yang dianggap "stabil" (paid, biasanya tidak gratis, kualitas konsisten)
STABLE_HINTS = ("paid", "fixed", "tier", "pro", "max", "pro-max", "enterprise")

# Free/API providers / endpoints yang dipantau
FREE_ENDPOINTS = [
    "openrouter/free",
    "freemodel-dev",
]
FREE_MODEL_HINTS = ("free", "free-tier", "free model", "gratis", "free")

# ── Filter "model rendahan" — model kecil/murah yang TIDAK di-notifikasi ──
# Berlaku untuk baris MODEL BARU / HARGA BERUBAH / Model dihapus (Telegram).
# Hint low-tier dicocokkan sebagai KATA UTUH (\b...\b), bukan substring:
# "mini" tidak boleh menimpa "geMINI" (gemini) atau "MINImax".
LOW_TIER_SUFFIXES = (":batch", ":free", ":extended")
LOW_TIER_HINTS = ("mini", "nano", "micro", "small", "tiny", "lite", "light", "flash", "flashx", "haiku")
LOW_TIER_HINT_RE = re.compile(r"\b(?:" + "|".join(LOW_TIER_HINTS) + r")\b", re.IGNORECASE)
LOW_TIER_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)b\b", re.IGNORECASE)  # ukuran parameter, mis. 1.7b / 7b / 14b
LOW_TIER_MAX_SIZE = 14             # model berukuran <=14B dianggap rendahan
MIN_NOTIFY_COMPLETION = 0.000001   # harga completion per juta di bawah ini = rendahan

# Status token
TOKEN_STATUS = {
    "OK": "OK",
    "MISSING": "TAK ADA (kosong di .env)",
    "INVALID": "INVALID",
    "ERROR": "ERROR",
    "SKIP": "SKIP (token tidak dipakai)",
}


def fmt_price(value):
    """Format harga per juta token jadi string readable."""
    if value is None:
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num == 0:
        return "0"
    if num == int(num):
        return str(int(num))
    # 10 desimal: harga kecil (mis. 0.00000008) tidak boleh jadi "0"
    return f"{num:.10f}".rstrip("0").rstrip(".")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def read_env_var(name):
    """Baca nilai dari ~/.hermes/.env (hanya baris KEY=VALUE, tepati comment)."""
    if not os.path.exists(ENV_FILE):
        return None
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or not line or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                if key.strip() == name:
                    return val.strip().strip('"').strip("'")
    except Exception:
        pass
    return None


def fetch_openrouter_models(use_token=False):
    """Ambil daftar model dari OpenRouter API."""
    url = "https://openrouter.ai/api/v1/models"
    headers = {
        "User-Agent": "model-health-check/1.0",
        "Accept": "application/json",
    }
    if use_token:
        token = get_openrouter_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.load(resp)
    return payload.get("data", [])


def get_openrouter_token():
    """Baca token OpenRouter dari .env. Return None kalau tidak ada."""
    return read_env_var("OPENROUTER_API_KEY")


def check_openrouter_token():
    """
    Cek status token OpenRouter.
    Return: (status, detail)
      status in {OK, MISSING, INVALID, ERROR, SKIP}
    """
    token = get_openrouter_token()
    if not token:
        return ("MISSING", "OPENROUTER_API_KEY tidak ada di .env")

    # Coba fetch models dengan token — 200 = valid, 401 = invalid, lain-lain = ERROR
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/models",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "model-health-check/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            code = resp.status
            if code == 200:
                return ("OK", "Token valid (200 OK)")
            elif code == 401:
                return ("INVALID", "Token invalid / tidak punya akses (401)")
            else:
                return ("ERROR", f"HTTP {code}")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return ("INVALID", "Token invalid / tidak punya akses (401)")
        elif e.code == 403:
            return ("INVALID", "Token tidak punya izin (403)")
        else:
            return ("ERROR", f"HTTP {e.code}")
    except urllib.error.URLError as e:
        return ("ERROR", f"Network: {e.reason}")
    except Exception as e:
        return ("ERROR", str(e))


def extract_snapshot(models):
    """Buat snapshot: model -> {harga per juta token, status, sumber API}."""
    snap = {}
    for m in models:
        mid = m.get("id")
        if not mid:
            continue
        pricing = m.get("pricing") or {}
        prompt = pricing.get("prompt")
        completion = pricing.get("completion")
        image = pricing.get("image")
        audio = pricing.get("audio")

        def to_num(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return 0.0

        prompt_num = to_num(prompt)
        completion_num = to_num(completion)
        image_num = to_num(image)
        audio_num = to_num(audio)

        entry = {
            "prompt": fmt_price(prompt_num) if prompt_num > 0 else None,
            "completion": fmt_price(completion_num) if completion_num > 0 else None,
            "image": fmt_price(image_num) if image_num > 0 else None,
            "audio": fmt_price(audio_num) if audio_num > 0 else None,
        }

        # Status: gratis jika semua harga 0, selain itu 'paid'
        if prompt_num == 0 and completion_num == 0 and image_num == 0 and audio_num == 0:
            entry["status"] = "gratis"
            entry["amount_per_million"] = 0
        else:
            entry["amount_per_million"] = prompt_num + completion_num + image_num + audio_num
            entry["status"] = "paid"
            entry["sticky"] = True

        entry["notable"] = is_notable_model(mid, entry)
        snap[mid] = entry
    return snap


def is_model_free(model):
    """Deteksi apakah model bersifat gratis (free)."""
    mid = model.get("id", "")
    pricing = model.get("pricing") or {}
    # Suffix :free (biasanya, tapi cek juga pricing tidak 0)
    mid_lower = mid.lower()
    for hint in FREE_MODEL_HINTS:
        if hint in mid_lower:
            return True
    # openrouter/free atau endpoint bebas
    endpoints = model.get("endpoints") or []
    if isinstance(endpoints, list):
        for ep in endpoints:
            if isinstance(ep, str) and "free" in ep.lower():
                return True
            if isinstance(ep, dict):
                ep_id = ep.get("id") or ep.get("name") or ""
                if "free" in ep_id.lower():
                    return True
    # cek pricing
    prompt = pricing.get("prompt")
    completion = pricing.get("completion")
    if prompt in (0, "0") and completion in (0, "0"):
        return True
    return False


def is_notable_model(mid, entry):
    """True kalau model layak di-notifikasi (bukan model rendahan/murah).

    Yang dianggap rendahan (TIDAK diberitahukan di Telegram):
    - varian :batch / :free / :extended
    - nama mengandung kata mini/nano/micro/small/tiny/lite/light/flash/flashx/haiku
      (kata utuh — "gemini"/"minimax" TIDAK ikut tersaring)
    - ukuran parameter <=14B (mis. 1.7b, 3b, 7b, 8b)
    - gratis (semua harga 0) atau harga completion/prompt per juta
      di bawah MIN_NOTIFY_COMPLETION
    """
    mid_l = mid.lower()
    if any(s in mid_l for s in LOW_TIER_SUFFIXES):
        return False
    if LOW_TIER_HINT_RE.search(mid_l):
        return False
    m = LOW_TIER_SIZE_RE.search(mid_l)
    if m:
        try:
            if float(m.group(1)) <= LOW_TIER_MAX_SIZE:
                return False
        except (TypeError, ValueError):
            pass
    if entry.get("status") == "gratis":
        return False
    try:
        comp = float(entry.get("completion") or 0)
        prompt = float(entry.get("prompt") or 0)
    except (TypeError, ValueError):
        comp = prompt = 0.0
    return max(comp, prompt) >= MIN_NOTIFY_COMPLETION


def get_free_api_models(models):
    """
    Return list of free/low-cost APIs:
    - openrouter/free
    - freemodel-dev (keyless)
    - model bebas (:free suffix atau pricing 0)
    """
    free_models = []
    model_ids = set()
    for m in models:
        mid = m.get("id", "")
        if not mid:
            continue
        if mid in model_ids:
            continue
        if is_model_free(m):
            entry = {
                "model": mid,
                "pricing": m.get("pricing") or {},
                "endpoints": m.get("endpoints") or [],
                "provider": m.get("provider") or "",
                "free": True,
            }
            free_models.append(entry)
            model_ids.add(mid)

    # Filter free/low-cost:
    # - openrouter/free (router)
    # - freemodel-dev (keyless)
    # - model bersertifikat :free / gratis
    filtered = []
    for entry in free_models:
        mid = entry["model"]
        if "openrouter/free" == mid or "freemodel-dev" in mid:
            filtered.append(entry)
            continue
        pricing = entry.get("pricing") or {}
        if any(pricing.get(k) in (0, "0", None, "0.0") for k in ["prompt", "completion", "image", "audio"]):
            filtered.append(entry)
    return filtered


def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE) as f:
                return json.load(f) or {}
        except Exception:
            pass
    return {SNAPSHOT_KEY: {}, METADATA_KEY: {"last_run": None, "source": "openrouter"}}


def save_history(history):
    tmp = HISTORY_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)
    os.replace(tmp, HISTORY_FILE)


def detect_changes(current_snap, history):
    """Bandung snapshot sekarang dengan snapshot terakhir."""
    changed = []
    snapshots = history.setdefault(SNAPSHOT_KEY, {})
    prev_ts = max(snapshots.keys()) if snapshots else None
    prev_snap = snapshots.get(prev_ts, {})

    for mid, cur in current_snap.items():
        prev = prev_snap.get(mid, {})
        prev_prompt = prev.get("prompt")
        prev_comp = prev.get("completion")
        cur_prompt = cur.get("prompt")
        cur_comp = cur.get("completion")

        if prev_prompt is not None and cur_prompt is not None:
            prev_num = float(prev_prompt)
            cur_num = float(cur_prompt)
            if prev_num > 0:
                pct = (cur_num - prev_num) / prev_num * 100
                cur["price_change_pct"] = round(pct, 3)
                cur["prev_prompt"] = prev_prompt
                cur["prev_completion"] = prev_comp or "—"
                if pct > 0.001:
                    cur["status"] = "naik"
                elif pct < -0.001:
                    cur["status"] = "turun"
                else:
                    cur["status"] = "stabil"

        elif prev_comp is not None and cur_comp is not None:
            prev_num = float(prev_comp)
            cur_num = float(cur_comp)
            if prev_num > 0:
                pct = (cur_num - prev_num) / prev_num * 100
                cur["price_change_pct"] = round(pct, 3)
                cur["prev_prompt"] = prev_prompt or "—"
                cur["prev_completion"] = prev_comp
                if pct > 0.001:
                    cur["status"] = "naik"
                elif pct < -0.001:
                    cur["status"] = "turun"
                else:
                    cur["status"] = "stabil"

        if cur.get("prompt") == "0" and cur.get("completion") == "0":
            cur["status"] = "gratis"
        elif mid not in prev_snap:
            cur["status"] = "baru"

        changed.append(cur)

    # Model yang dihapus dari API
    current_ids = set(current_snap.keys())
    history_ids = set(prev_snap.keys())
    for mid in sorted(history_ids - current_ids):
        entry = prev_snap[mid]
        entry["status"] = "dihapus"
        changed.append(entry)

    return changed


def build_summary(current_snap, changed, token_status, free_apis, token_ok):
    """
    Bangun teks ringkasan + data mentah.
    token_status: (status, detail) tuple
    token_ok: bool (token valid / dapat digunakan)
    free_apis: list model bebas/terpantau
    """
    lines = []
    total = len(current_snap)
    free = sum(1 for v in current_snap.values() if v.get("status") == "gratis")
    sticky = [m for m, v in current_snap.items() if v.get("sticky")]
    # Hanya model "notable" (bukan rendahan) yang muncul di notifikasi
    up = [m for m, v in current_snap.items() if v.get("status") == "naik" and v.get("notable")]
    down = [m for m, v in current_snap.items() if v.get("status") == "turun" and v.get("notable")]
    baru = [m for m, v in current_snap.items() if v.get("status") == "baru" and v.get("notable")]
    low_baru = sum(1 for v in current_snap.values() if v.get("status") == "baru" and not v.get("notable"))
    hapus = [v for v in changed if v.get("status") == "dihapus" and v.get("notable", False)]

    lines.append("OpenRouter Model Health Check")
    lines.append(f"Time (UTC) : {now_iso()}")
    lines.append(f"Token      : {token_status[0]}")
    if token_status[0] == "OK":
        lines.append(f"Token detail: {token_status[1]}")
    elif token_status[0] in ("MISSING", "INVALID"):
        lines.append(f"Token detail: {token_status[1]}")
    if token_status[0] == "SKIP":
        lines.append("Token detail: token tidak dipakai (skipping)")

    # Ringkasan model
    lines.append(f"Total model: {total} | Gratis: {free} | Sticky(stabil): {len(sticky)}")
    if baru:
        extra = f" (+{low_baru} rendahan dilewati)" if low_baru else ""
        lines.append(f"MODEL BARU: {', '.join(baru[:8])}{extra}")
    if up or down:
        parts = []
        if up:
            parts.append("naik=" + ", ".join(up[:8]))
        if down:
            parts.append("turun=" + ", ".join(down[:8]))
        lines.append("HARGA BERUBAH: " + " | ".join(parts))
    if hapus:
        lines.append(f"Model dihapus: {', '.join(hapus[:8])}")

    # Free API / free model
    if free_apis:
        lines.append("")
        lines.append("=== Free / API bebas (dipantau) ===")
        for fa in free_apis:
            mid = fa.get("model", "unknown")
            pricing = fa.get("pricing") or {}
            lines.append(f"- {mid}")
            if pricing:
                p = pricing.get("prompt")
                c = pricing.get("completion")
                if p not in (None, "0", "0.0"):
                    lines.append(f"    prompt: {p}")
                if c not in (None, "0", "0.0"):
                    lines.append(f"    completion: {c}")
            if isinstance(fa.get("endpoints"), list):
                for ep in fa["endpoints"]:
                    if isinstance(ep, str):
                        lines.append(f"    ep: {ep}")
                    elif isinstance(ep, dict):
                        ep_id = ep.get("id") or ep.get("name") or ""
                        lines.append(f"    ep: {ep_id}")
    lines.append("")

    # Tabel top 10
    rows = sorted(
        [(m, v) for m, v in current_snap.items() if v.get("notable") and (v.get("sticky") or v.get("prompt") not in (None, "0"))],
        key=lambda kv: float(kv[1].get("completion") or 0),
        reverse=True,
    )[:10]
    if rows:
        lines.append("Top harganya (sticky/stabil):")
        lines.append(f"{'MODEL':<45} {'PROMPT/MIL':>12} {'COMPLETION/MIL':>15}")
        for mid, v in rows:
            lines.append(f"{mid:<45} {v.get('prompt') or '—':>12} {v.get('completion') or '—':>15}")
        lines.append("")

    # Data mentah untuk Q&A
    qa_data = []
    for mid, v in current_snap.items():
        qa_data.append({
            "model": mid,
            "prompt_per_million": v.get("prompt"),
            "completion_per_million": v.get("completion"),
            "status": v.get("status"),
            "price_change_pct": v.get("price_change_pct"),
            "notable": v.get("notable", False),
        })

    return "\n".join(lines), qa_data


def main():
    print("Fetching OpenRouter models...", file=sys.stderr)

    # Baca token
    token = get_openrouter_token()
    token_status = ("SKIP", "token tidak dipakai (belum di-set di .env)")
    token_ok = False

    if token:
        st, det = check_openrouter_token()
        token_status = (st, det)
        token_ok = (st == "OK")
    else:
        token_status = ("MISSING", "OPENROUTER_API_KEY tidak ada di .env")
        token_ok = False

    # Ambil model (pakai token kalau ada)
    use_token = bool(token.strip()) if token else False
    try:
        models = fetch_openrouter_models(use_token=use_token)
    except Exception as e:
        print(f"ERROR fetching: {e}", file=sys.stderr)
        sys.exit(1)

    current_snap = extract_snapshot(models)
    history = load_history()
    changed = detect_changes(current_snap, history)

    # Simpan snapshot
    ts = now_iso()
    history[SNAPSHOT_KEY][ts] = current_snap
    history[METADATA_KEY]["last_run"] = ts
    history[METADATA_KEY]["token_status"] = token_status[0]
    history[METADATA_KEY]["token_detail"] = token_status[1]
    save_history(history)

    # Free API / free model monitoring
    free_apis = get_free_api_models(models)

    # Ringkasan
    summary, qa_data = build_summary(current_snap, changed, token_status, free_apis, token_ok)
    print(summary)

    # Simpan qa data
    qa_file = os.path.join(HERE, "qa_riwayat.json")
    json.dump(qa_data, open(qa_file, "w"), indent=2, ensure_ascii=False)

    # Simpan token status ke riwayat (sudah di atas)
    # Simpan free API data ke qa_riwayat (opsional)
    with open(os.path.join(HERE, "qa_riwayat_free.json"), "w") as f:
        json.dump({"free_apis": [fa["model"] for fa in free_apis]}, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
