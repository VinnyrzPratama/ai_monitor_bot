"""
Telegram AI Monitor Bot (Versi Indonesia)
=========================================
Fitur:
  1. Memantau harga model AI (per model) -> alert kenaikan/minim.
  2. Memantau token model AI yang TERSEDIA FREE TIER -> alert habis/rendah.

Cara menjalankan:
    python bot.py <TOKEN_TELEGRAM> [admin_user_id]

Ganti <TOKEN_TELEGRAM> dengan token bot yang didapat dari @BotFather.
admin_user_id = ID Telegram admin (opsional, untuk alert global).
"""

import asyncio
import json
import os
import threading
import time
import urllib.request
import logging
import random
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    JobQueue,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("AIMonitorBot")

# ═══════════════════════════════════════════════════════════════════════════
#  RENDER FREE KEEP-ALIVE HACK
#  Render free web services spin down after ~15 min with no INBOUND traffic.
#  A polling bot only makes OUTBOUND calls, so Render thinks it is idle.
#  Fix: run a tiny HTTP server on $PORT in a thread. UptimeRobot (free)
#  pings https://<your-service>.onrender.com/healthz every 5 min, and this
#  process also self-pings its own public URL every 10 min. Both count as
#  inbound traffic and reset Render's 15-min idle timer.
#  No extra dependency: stdlib http.server only.
# ═══════════════════════════════════════════════════════════════════════════

KEEPALIVE_INTERVAL_SEC = 600  # 10 min, must stay < 900 (15 min idle window)


def _start_health_server() -> None:
    """Serve GET / , /health, /healthz on $PORT in a daemon thread."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            if self.path in ("/", "/health", "/healthz"):
                body = b'{"status":"ok","bot":"ai_monitor_bot"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):  # silence per-request logs
            pass

    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True, name="health-server").start()
    logger.info(f"Health server listening on 0.0.0.0:{port} (/healthz)")


def _start_self_ping() -> None:
    """Every 10 min, GET our own public /healthz so Render sees inbound traffic."""
    base = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("KEEPALIVE_URL") or "").rstrip("/")
    if not base:
        logger.info("No RENDER_EXTERNAL_URL set; self-ping disabled (UptimeRobot still works).")
        return

    def _loop():
        time.sleep(60)  # let the health server come up first
        while True:
            try:
                with urllib.request.urlopen(base + "/healthz", timeout=10) as r:
                    logger.info(f"Self-ping {base}/healthz -> {r.status}")
            except Exception as e:
                logger.warning(f"Self-ping failed: {e}")
            time.sleep(KEEPALIVE_INTERVAL_SEC)

    threading.Thread(target=_loop, daemon=True, name="self-ping").start()


def start_keepalive() -> None:
    _start_health_server()
    _start_self_ping()


DB_NAME = "ai_monitor.db"
CONFIG_FILE = Path("config.json")


# ═══════════════════════════════════════════════════════════════════════════
#  DATABASE
# ═══════════════════════════════════════════════════════════════════════════

def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_NAME, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS models (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT UNIQUE NOT NULL,
            provider   TEXT NOT NULL DEFAULT 'Unknown',
            price_usd  REAL DEFAULT 0,
            price_last_checked TEXT,
            free_limit INTEGER,
            free_used  INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS history (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            model_id   INTEGER NOT NULL,
            price      REAL NOT NULL,
            checked_at TEXT NOT NULL,
            FOREIGN KEY (model_id) REFERENCES models(id)
        );
        CREATE INDEX IF NOT EXISTS idx_history_model ON history(model_id);
        """
    )
    conn.commit()
    conn.close()


# ═══════════════════════════════════════════════════════════════════════════
#  KONFIGURASI
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class AppConfig:
    price_update_interval_min: int = 2
    alert_min_free_tokens: int = 1000
    alert_price_change_pct: float = 10.0
    data_source: str = "demo"
    api_url: str = ""

    @classmethod
    def load(cls) -> "AppConfig":
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return cls(**data)
        return cls()

    def save(self) -> None:
        CONFIG_FILE.write_text(json.dumps(self.__dict__, indent=2, ensure_ascii=False), encoding="utf-8")


# ═══════════════════════════════════════════════════════════════════════════
#  DATA SOURCE (sumber data harga model AI)
# ═══════════════════════════════════════════════════════════════════════════

class DataSource:
    async def fetch_models(self) -> List[Dict[str, Any]]:
        """Kembalikan list model: {name, provider, price_usd, free_limit}"""
        raise NotImplementedError


class DemoDataSource(DataSource):
    """
    Data source demo yang menghasilkan data realistis.
    Ganti dengan implementasi sesungguhnya nanti.
    """

    async def fetch_models(self) -> List[Dict[str, Any]]:
        return [
            {"name": "GPT-4o", "provider": "OpenAI", "price_usd": round(random.uniform(2, 15), 4), "free_limit": 0},
            {"name": "GPT-3.5 Turbo", "provider": "OpenAI", "price_usd": round(random.uniform(0.1, 0.5), 4), "free_limit": 350000},
            {"name": "Claude 3.5 Sonnet", "provider": "Anthropic", "price_usd": round(random.uniform(3, 18), 4), "free_limit": 0},
            {"name": "Gemini 1.5 Pro", "provider": "Google", "price_usd": round(random.uniform(1.5, 12), 4), "free_limit": 500000},
            {"name": "Llama 3.1 70B", "provider": "Meta", "price_usd": round(random.uniform(0.2, 1.0), 4), "free_limit": 0},
            {"name": "DeepSeek Coder", "provider": "DeepSeek", "price_usd": round(random.uniform(0.05, 0.15), 4), "free_limit": 100000},
            {"name": "Falcon 180B", "provider": "TII", "price_usd": round(random.uniform(0.1, 0.4), 4), "free_limit": 0},
            {"name": "Whisper Large", "provider": "OpenAI", "price_usd": round(random.uniform(0.02, 0.08), 4), "free_limit": 0},
        ]


class OpenRouterDataSource(DataSource):
    """
    Data source untuk OpenRouter (https://openrouter.ai).
    Route API request ke berbagai provider AI, dapatkan daftar model + harga.
    """

    def __init__(self, api_key: str, base_url: str = "https://openrouter.ai/api/v1"):
        self.api_key = api_key
        self.base_url = base_url
        self.session = None  # akan diinisialisasi di build

    async def fetch_models(self) -> List[Dict[str, Any]]:
        """Ambil daftar model dari OpenRouter API."""
        if self.session is None:
            self.session = aiohttp.ClientSession(headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            })
        try:
            async with self.session.get(f"{self.base_url}/models", timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    logger.error(f"OpenRouter API error: {resp.status}")
                    return []
                data = await resp.json()
                models = []
                for item in data.get("data", []):
                    models.append({
                        "name": item.get("name"),
                        "provider": item.get("id", "").split("/")[-1] if item.get("id") else "Unknown",
                        "price_usd": self._extract_price(item),
                        "free_limit": self._extract_free_limit(item),
                    })
                return models
        except Exception as e:
            logger.error(f"OpenRouter fetch error: {e}")
            return []

    def _extract_price(self, item: Dict) -> float:
        """Ekstrak harga dari ratas pekerjaan (prompt/completion)."""
        pricing = item.get("pricing", {})
        prompt = pricing.get("prompt", "0")
        completion = pricing.get("completion", "0")
        return 0.0  # placeholder — harus parse string harga

    def _extract_free_limit(self, item: Dict) -> int:
        """Ekstrak batas free tier dari metadata."""
        return 0

    async def close(self):
        if self.session:
            await self.session.close()


# ═══════════════════════════════════════════════════════════════════════════
#  MANAJEMEN MODEL (CRUD + HISTORY)
# ═══════════════════════════════════════════════════════════════════════════

class ModelManager:
    def __init__(self, config: AppConfig):
        self.config = config
        self.dataSource: DataSource = DemoDataSource()

    async def refresh_all(self) -> None:
        models = await self.dataSource.fetch_models()
        if not models:
            logger.warning("No models fetched from data source.")
            return
        conn = get_conn()
        cur = conn.cursor()
        for m in models:
            cur.execute(
                """
                INSERT INTO models (name, provider, price_usd, free_limit, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET price_usd=excluded.price_usd,
                                                 free_limit=excluded.free_limit,
                                                 updated_at=excluded.updated_at
                """,
                (m["name"], m["provider"], m["price_usd"], m.get("free_limit", 0),
                 datetime.now().isoformat(), datetime.now().isoformat()),
            )
            cur.execute(
                "INSERT INTO history (model_id, price, checked_at) SELECT id, ?, ? FROM models WHERE name=?",
                (m["price_usd"], datetime.now().isoformat(), m["name"]),
            )
        conn.commit()
        conn.close()
        logger.info(f"Refreshed {len(models)} models from data source.")

    def get_all(self) -> List[Dict[str, Any]]:
        conn = get_conn()
        rows = conn.execute("SELECT * FROM models ORDER BY name").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def get(self, name: str) -> Optional[Dict[str, Any]]:
        conn = get_conn()
        row = conn.execute("SELECT * FROM models WHERE name=?", (name,)).fetchone()
        conn.close()
        return dict(row) if row else None

    def add(self, name: str, provider: str, price_usd: float, free_limit: int = 0) -> int:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO models (name, provider, price_usd, free_limit, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (name, provider, price_usd, free_limit,
             datetime.now().isoformat(), datetime.now().isoformat()),
        )
        conn.commit()
        model_id = cur.lastrowid
        conn.close()
        return model_id

    def remove(self, name: str) -> bool:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM models WHERE name=?", (name,))
        conn.commit()
        removed = cur.rowcount > 0
        conn.close()
        return removed

    def update_price(self, name: str, price_usd: float) -> None:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE models SET price_usd=?, updated_at=?, price_last_checked=? WHERE name=?",
            (price_usd, datetime.now().isoformat(), datetime.now().isoformat(), name),
        )
        conn.commit()
        conn.close()

    def get_free_usage(self, name: str) -> Optional[Dict[str, Any]]:
        m = self.get(name)
        if not m:
            return None
        free_limit = m["free_limit"] or 0
        free_used = m["free_used"] or 0
        return {
            "limit": free_limit,
            "used": free_used,
            "remaining": free_limit - free_used,
        }

    def set_free_limit(self, name: str, limit: int) -> None:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE models SET free_limit=?, updated_at=? WHERE name=?",
            (limit, datetime.now().isoformat(), name),
        )
        conn.commit()
        conn.close()

    def set_free_used(self, name: str, used: int) -> None:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE models SET free_used=?, updated_at=? WHERE name=?",
            (used, datetime.now().isoformat(), name),
        )
        conn.commit()
        conn.close()

    def price_history(self, name: str, limit: int = 10) -> List[Dict[str, Any]]:
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM history WHERE model_id=(SELECT id FROM models WHERE name=?) ORDER BY checked_at DESC LIMIT ?",
            (name, limit),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


# ═══════════════════════════════════════════════════════════════════════════
#  MONITOR FREE TOKEN
# ═══════════════════════════════════════════════════════════════════════════

class FreeTokenMonitor:
    def __init__(self, config: AppConfig):
        self.config = config
        self.model_mgr = ModelManager(config)

    def check_all(self) -> List[Dict[str, Any]]:
        alerts = []
        for m in self.model_mgr.get_all():
            if not m["free_limit"] or m["free_limit"] <= 0:
                continue
            remaining = m["free_limit"] - (m["free_used"] or 0)
            if remaining <= 0:
                status = "EXPIRED"
            elif remaining <= self.config.alert_min_free_tokens:
                status = "LOW"
            else:
                continue

            alerts.append({
                "name": m["name"],
                "provider": m["provider"],
                "free_limit": m["free_limit"],
                "free_used": m["free_used"] or 0,
                "remaining": remaining,
                "status": status,
                "alert": status == "EXPIRED",
            })
        return alerts

    def consume_tokens(self, name: str, amount: int) -> None:
        m = self.model_mgr.get(name)
        if not m or not (m["free_limit"] and m["free_limit"] > 0):
            return
        usage = (m["free_used"] or 0) + amount
        self.model_mgr.set_free_used(name, usage)

    def get_status_brief(self, name: str) -> Optional[Dict[str, Any]]:
        m = self.model_mgr.get(name)
        if not m:
            return None
        free_limit = m["free_limit"] or 0
        free_used = m["free_used"] or 0
        remaining = free_limit - free_used
        if free_limit <= 0:
            return {"name": name, "limit": 0, "used": free_used, "remaining": remaining, "text": "Tidak ada free tier."}
        return {
            "name": name,
            "limit": free_limit,
            "used": free_used,
            "remaining": remaining,
            "text": f"{remaining:,} token tersisa ({remaining/free_limit*100:.0f}%).",
        }

# ── BOT TELEGRAM ──
class AIMonitorBot:
    def __init__(self, token: str, admin_user_id: Optional[int] = None):
        self.token = token
        self.admin_user_id = admin_user_id
        self.config = AppConfig.load()
        self.model_mgr = ModelManager(self.config)
        self.free_monitor = FreeTokenMonitor(self.config)
        self._closed = False

        # Simpan chat user yg sudah pakai bot (supaya alert bisa terkirim)
        self._user_chat_ids: Dict[int, int] = {}

        init_db()

    def build_application(self) -> Application:
        """Build Application (API v22.x)."""
        application = Application.builder().token(self.token).build()
        # Command handlers
        application.add_handler(CommandHandler("start", self._cmd_start))
        application.add_handler(CommandHandler("help", self._cmd_help))
        application.add_handler(CommandHandler("models", self._cmd_models))
        application.add_handler(CommandHandler("add", self._cmd_add))
        application.add_handler(CommandHandler("remove", self._cmd_remove))
        application.add_handler(CommandHandler("check", self._cmd_check))
        application.add_handler(CommandHandler("stats", self._cmd_stats))
        application.add_handler(CommandHandler("free", self._cmd_free))
        application.add_handler(CommandHandler("add_free", self._cmd_add_free))
        application.add_handler(CommandHandler("use_free", self._cmd_use_free))
        application.add_handler(CommandHandler("alert", self._cmd_alert))
        application.add_handler(CommandHandler("report", self._cmd_report))
        application.add_handler(CallbackQueryHandler(self._cb_menu))
        # Text message handler (untuk flow add_free / use_free)
        application.add_handler(MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            self._process_user_message
        ))
        return application

        return application

    async def _process_user_message(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        """Handle text messages (follow-up steps for add_free / use_free)."""
        msg = update.message
        if not msg.text:
            return

        # Check if user has pending add_free step
        if ctx.user_data.get("set_free_step") == "model":
            await self._process_add_free(update, ctx)
            return
        if ctx.user_data.get("set_free_step") == "amount":
            await self._process_add_free(update, ctx)
            return
        if ctx.user_data.get("set_use_step") == "use":
            await self._process_use(update, ctx)
            return

    def _setup_job_queue(self, application: Application) -> None:
        job_queue = application.job_queue
        if job_queue is None:
            logger.warning("JobQueue is None (install python-telegram-bot[job-queue]); periodic checks disabled.")
            return
        job_queue.run_repeating(self._job_periodic_check, interval=self.config.price_update_interval_min * 60)

    # ─── Command: start ────────────────────────────────────────────────

    async def _cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        self._user_chat_ids[user.id] = update.effective_chat.id

        text = (
            "👋 Halo! Aku adalah **AI Monitor Bot**.\n\n"
            "Fitur yang tersedia:\n"
            "• `/models` — daftar model yang dipantau.\n"
            "• `/add` — tambah model baru ke daftar pantau.\n"
            "• `/remove` — hapus model dari daftar.\n"
            "• `/check` — cek harga terbaru semua model.\n"
            "• `/stats` — statistik pemantauan singkat.\n"
            "• `/free` — cek free token (batas & sisa) model AI berskala gratis.\n"
            "• `/alert` — atur ambang batas alert (harga naik atau token menipis).\n"
            "• `/report` — laporan penuh.\n\n"
            "Gunakan tombol inline di bawah ini untuk aksi cepat."
        )
        await update.message.reply_text(text)

    # ─── Command: help ─────────────────────────────────────────────────

    async def _cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        text = (
            "📖 **Petunjuk Penggunaan**\n\n"
            "### 1. Pantau harga model AI\n"
            "Tambah model: `/add`\n"
            "Lihat daftar: `/models`\n"
            "Cek harga: `/check`\n\n"
            "### 2. Pantau free token\n"
            "Lihat status free token: `/free`\n"
            "Set ambang batas: `/alert` → pilih 'set free token'.\n"
            "Bot akan mengirim notifikasi jika token kurang dari ambang.\n\n"
            "### 3. Alert\n"
            "Atur ambang: `/alert`.\n"
            "Bot akan notifikasi jika harga naik > ambang atau free token kurang."
        )
        await update.message.reply_text(text, parse_mode="Markdown")

    # ─── Command: models ───────────────────────────────────────────────

    async def _cmd_models(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        models = self.model_mgr.get_all()
        if not models:
            await update.message.reply_text("📋 Belum ada model yang dipantau.\nGunakan `/add` untuk menambah.")
            return

        lines = []
        for m in models:
            free = self.free_monitor.get_status_brief(m["name"])
            ftext = f" | {free['text']}" if free and free["text"] else ""
            lines.append(f"• **{m['name']}** ({m['provider']}) — ${m['price_usd']:.4f}/unit{ftext}")

        msg = "📋 **Model Dipantau**\n" + "\n".join(lines)
        await update.message.reply_text(msg)

        keyboard = [
            [InlineKeyboardButton("📊 Lihat Laporan", callback_data="report_month")],
            [InlineKeyboardButton("🔄 Refresh", callback_data="refresh")],
        ]
        await update.message.reply_text("Pilihan cepat:", reply_markup=InlineKeyboardMarkup(keyboard))

    # ─── Command: add ──────────────────────────────────────────────────

    async def _cmd_add(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        keyboard = [[InlineKeyboardButton("✖ Batal", callback_data="cancel_add")]]
        await msg.reply_text("Tambah model:\n1. Nama model…\n2. Provider…\n3. Harga ($USD)…\n4. Free token limit…",
                            reply_markup=InlineKeyboardMarkup(keyboard))
        ctx.user_data["add_step"] = 1
        await msg.reply_text("📝 Langkah 1/4: nama model?")

    # ─── Command: remove ───────────────────────────────────────────────

    async def _cmd_remove(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        models = self.model_mgr.get_all()
        if not models:
            await update.message.reply_text("📋 Belum ada model untuk dihapus.")
            return
        names = [m["name"] for m in models]
        keyboard = [[InlineKeyboardButton(name, callback_data=f"rm:{name}") for name in names]]
        await update.message.reply_text("Hapus model:", reply_markup=InlineKeyboardMarkup(keyboard))

    # ─── Command: add free ─────────────────────────────────────────────────
    async def _cmd_add_free(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        await msg.reply_text("📦 Masukkan nama model yang mau dapat free token (contoh: DeepSeek Coder):")
        ctx.user_data["set_free_step"] = "model"

    async def _cmd_use_free(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        await msg.reply_text("🪙 Masukkan jumlah token yang dipakai (contoh: 1000):")
        ctx.user_data["set_use_step"] = "use"

    # ─── Command: check ────────────────────────────────────────────────

    async def _cmd_check(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self.model_mgr.refresh_all()
        models = self.model_mgr.get_all()
        lines = []
        for m in models:
            free = self.free_monitor.get_status_brief(m["name"])
            ftext = f" | {free['text']}" if free and free["text"] else ""
            lines.append(f"• **{m['name']}** ({m['provider']}) — ${m['price_usd']:.4f}/unit{ftext}")
        msg = "🔍 **Harga Terbaru**\n" + "\n".join(lines)
        await update.message.reply_text(msg)

    # ─── Command: stats ────────────────────────────────────────────────

    async def _cmd_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        models = self.model_mgr.get_all()
        total_tokens = sum(max(0, (m["free_limit"] or 0) - (m["free_used"] or 0)) for m in models)
        msg = (
            f"📊 **Statistik Pemantauan**\n"
            f"Model dipantau: {len(models)}\n"
            f"Total free token tersisa: {total_tokens:,}\n"
            f"Data terakhir diperbarui: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
            f"Interval check: {self.config.price_update_interval_min} menit"
        )
        await update.message.reply_text(msg)

    # ─── Command: free ─────────────────────────────────────────────────

    async def _cmd_free(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        models = self.model_mgr.get_all()
        if not models:
            await update.message.reply_text("📋 Belum ada model.")
            return
        lines = []
        low_count = 0
        for m in models:
            if not (m["free_limit"] and m["free_limit"] > 0):
                continue
            remaining = (m["free_limit"] or 0) - (m["free_used"] or 0)
            if remaining <= 0:
                status = "⚠️ HABIS"
                low_count += 1
            elif remaining <= self.config.alert_min_free_tokens:
                status = "🟠 TIDAK AMAN"
                low_count += 1
            lines.append(f"• {m['name']} ({m['provider']}): {m['free_used']:,}/{m['free_limit']:,} → {status}")
        msg = "🪙 **Free Token Model AI**\n" + ("\n".join(lines) if lines else "Tidak ada model dengan free tier.")
        if low_count:
            msg += f"\n\n⚠️ Ada {low_count} model yang rawan/habis."
        await update.message.reply_text(msg)

    # ─── Command: alert ────────────────────────────────────────────────

    async def _cmd_alert(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        keyboard = [
            [InlineKeyboardButton("🔔 Harga naik >10%", callback_data="alert_price_10")],
            [InlineKeyboardButton("🟢 Free token < 500", callback_data="alert_free_500")],
            [InlineKeyboardButton("🔵 Free token < 1000", callback_data="alert_free_1000")],
            [InlineKeyboardButton("⚙️ Setel limit manual", callback_data="free_manual")],
            [InlineKeyboardButton("❌ Batalkan", callback_data="alert_cancel")],
        ]
        await update.message.reply_text("Atur ambang alert:", reply_markup=InlineKeyboardMarkup(keyboard))

    # ─── Command: report ───────────────────────────────────────────────

    async def _cmd_report(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        models = self.model_mgr.get_all()
        if not models:
            await update.message.reply_text("Belum ada model dipantau.")
            return
        lines = []
        for m in models:
            hist = self.model_mgr.price_history(m["name"], 5)
            price_str = f"${m['price_usd']:.4f}"
            if hist:
                first = hist[-1]["price"]
                diff = m["price_usd"] - first
                pct = (diff / first * 100) if first else 0
                price_str += f" ({pct:+.1f}% dari awal)"
            lines.append(f"• {m['name']}: {price_str}")
        msg = "📈 **Laporan Model**\n" + "\n".join(lines)
        await update.message.reply_text(msg)

    # ─── Callback: inline menu ─────────────────────────────────────────

    async def _cb_menu(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        data = query.data
        chat = query.message

        if data == "refresh":
            await self.model_mgr.refresh_all()
            await chat.edit_text("🔄 Terbarus!")

        elif data.startswith("rm:"):
            name = data.split(":", 1)[1]
            if self.model_mgr.remove(name):
                await chat.edit_text(f"✅ Hapus {name}.")
            else:
                await chat.edit_text("⚠️ Gagal hapus (mungkin sudah tidak ada).")

        elif data == "report_month":
            await self._cmd_report(chat.reply, ctx)

        elif data == "alert_price_10":
            await self._set_alert_price(ctx, chat.chat_id, 10.0)

        elif data == "alert_free_500":
            await self._set_alert_free(ctx, chat.chat_id, 500)

        elif data == "alert_free_1000":
            await self._set_alert_free(ctx, chat.chat_id, 1000)

        elif data == "free_manual":
            await chat.reply_text("Masukkan limit free token baru (contoh: 5000):")
            ctx.user_data["set_free_step"] = "manual"

        elif data == "alert_cancel":
            await chat.reply_text("⚙️ Batalkan.")

        elif data == "cancel_add":
            ctx.user_data.pop("add_step", None)
            await chat.reply_text("✖ Dibatalkan.")

    async def _set_alert_price(self, ctx, user_id: int, threshold: float):
        self.config.alert_price_change_pct = threshold
        self.config.save()
        await ctx.bot.send_message(user_id, f"✅ Threshold harga: **${threshold:.1f}%** naik.")

    async def _set_alert_free(self, ctx, user_id: int, limit: int):
        self.config.alert_min_free_tokens = limit
        self.config.save()
        await ctx.bot.send_message(user_id, f"✅ Free token banding: **{limit:,}** token.")

    # ─── Job: periodic check ───────────────────────────────────────────

    async def _job_periodic_check(self, job: JobQueue) -> None:
        await self.model_mgr.refresh_all()

        # 1. Cek free token habis/menipis
        for a in self.free_monitor.check_all():
            model = self.model_mgr.get(a["name"])
            msg = (
                f"🔔 **ALERT**: {a['name']} ({model['provider']}) — {a['status'].upper()}!\n"
                f"Free token: {a['free_used']:,}/{a['free_limit']:,} (sisa {a['remaining']:,})"
            )
            await self._send_alert(msg)

        # 2. Cek kenaikan harga > threshold
        for m in self.model_mgr.get_all():
            hist = self.model_mgr.price_history(m["name"], 5)
            if len(hist) >= 2:
                prev = hist[-1]["price"]
                pct = (m["price_usd"] - prev) / prev * 100
                if abs(pct) >= self.config.alert_price_change_pct:
                    msg = (
                        f"📈 **Harga {m['name']}** berubah {pct:+.1f}% → "
                        f"${m['price_usd']:.4f}/unit (sebelumnya ${prev:.4f})"
                    )
                    await self._send_alert(msg)

    async def _send_alert(self, message: str) -> None:
        """Kirim alert ke admin (jika ada) dan ke semua user yg sudah pakai bot."""
        recipients = set()

        # Admin global
        if self.admin_user_id:
            recipients.add(self.admin_user_id)

        # Semua user yang sudah mengetik /start (chat_id mereka)
        recipients.update(self._user_chat_ids.values())

        for uid in recipients:
            try:
                await self._send_to_user(uid, message)
            except Exception as e:
                logger.error(f"Gagal kirim alert ke {uid}: {e}")

    async def _send_to_user(self, user_id: int, message: str) -> None:
        """Kirim pesan ke user yang sudah terdaftar sebagai chat_id."""
        from telegram import Bot
        bot = Bot(self.token)
        await bot.send_message(chat_id=user_id, text=message)

    # ─── Flow: add model ───────────────────────────────────────────────

    async def _process_add(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        step = ctx.user_data.get("add_step", 1)

        if step == 1:
            ctx.user_data["add_name"] = msg.text
            ctx.user_data["add_step"] = 2
            await msg.reply_text("Nama model oke. Sekarang provider? (contoh: OpenAI)")

        elif step == 2:
            ctx.user_data["add_provider"] = msg.text
            ctx.user_data["add_step"] = 3
            await msg.reply_text("Harga per unit (USD)? (contoh: 12.5)")

        elif step == 3:
            try:
                price = float(msg.text)
            except ValueError:
                await msg.reply_text("❌ Masukkan angka valid. Ulangi harga.")
                return
            ctx.user_data["add_price"] = price
            ctx.user_data["add_step"] = 4
            await msg.reply_text("Limit free token (0 = tanpa free tier)? (contoh: 100000)")

        elif step == 4:
            try:
                limit = int(msg.text)
            except ValueError:
                await msg.reply_text("❌ Masukkan angka valid. Ulangi limit.")
                return
            model_id = self.model_mgr.add(
                ctx.user_data["add_name"],
                ctx.user_data["add_provider"],
                ctx.user_data["add_price"],
                limit,
            )
            ctx.user_data.pop("add_step", None)
            await msg.reply_text(
                f"✅ Model **{ctx.user_data['add_name']}** ({ctx.user_data['add_provider']}) "
                f"didaftarkan: ${ctx.user_data['add_price']:.4f}/unit, free limit={limit}."
            )

    async def _process_add_free(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        step = ctx.user_data.get("set_free_step", "model")

        if step == "model":
            # Store model name and ask for free limit
            ctx.user_data["add_free_model"] = msg.text
            ctx.user_data["set_free_step"] = "amount"
            await msg.reply_text("💰 Masukkan batas free token baru (contoh: 300000):")
            return

        elif step == "amount":
            try:
                limit = int(msg.text)
            except ValueError:
                await msg.reply_text("❌ Masukkan angka valid. Ulangi.")
                return
            # Model name was stored from previous step
            model_name = ctx.user_data.get("add_free_model")
            if model_name:
                # Update existing model's free limit
                self.model_mgr.set_free_limit(model_name, limit)
                await msg.reply_text(
                    f"✅ Free limit **{model_name}** diperbarui: **{limit:,}** token."
                )
            else:
                await msg.reply_text("⚠️ Nama model tidak ditemukan. Tambah dulu modelnya lewat /add.")
            ctx.user_data.pop("add_free_model", None)
            ctx.user_data.pop("set_free_step", None)

        elif step == "use":
            # Ask model name first
            await msg.reply_text("📦 Nama model yang pakai token? (contoh: DeepSeek Coder):")
            ctx.user_data["set_use_model"] = msg.text
            ctx.user_data["set_use_step"] = "amount"
            return

        elif step == "amount":
            try:
                amount = int(msg.text)
            except ValueError:
                await msg.reply_text("❌ Masukkan angka valid. Ulangi.")
                return
            # Model name was stored from previous step
            model_name = ctx.user_data.get("set_use_model")
            if model_name:
                self.model_mgr.consume_tokens(model_name, amount)
                await msg.reply_text(
                    f"✅ Dipakai **{amount:,}** token dari **{model_name}**."
                )
            ctx.user_data.pop("set_use_model", None)
            ctx.user_data.pop("set_use_step", None)

    async def _process_use(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        step = ctx.user_data.get("set_use_step", "use")

        if step == "use":
            await msg.reply_text("📦 Nama model yang pakai token? (contoh: DeepSeek Coder):")
            ctx.user_data["set_use_model"] = msg.text
            ctx.user_data["set_use_step"] = "amount"
            return

        elif step == "amount":
            try:
                amount = int(msg.text)
            except ValueError:
                await msg.reply_text("❌ Masukkan angka valid. Ulangi.")
                return
            model_name = ctx.user_data.get("set_use_model")
            if model_name:
                self.model_mgr.consume_tokens(model_name, amount)
                await msg.reply_text(
                    f"✅ Dipakai **{amount:,}** token dari **{model_name}**."
                )
            ctx.user_data.pop("set_use_model", None)
            ctx.user_data.pop("set_use_step", None)

    # ─── Jalankan bot ──────────────────────────────────────────────────

    async def run(self) -> None:
        application = self.build_application()
        logger.info(f"Application built: {application}")
        logger.info(f"Application.handlers: {len(application.handlers)}")
        await application.initialize()
        self._setup_job_queue(application)

        logger.info("Memulai bot...")
        await application.start()
        # run_polling() blocking, pakai thread default event loop
        application.run_polling()


def main() -> None:
    # Token: env var first (Render secret), argv fallback for local runs.
    # NEVER hardcode it in the repo — the old token in render.yaml/Dockerfile
    # was public on GitHub and must be revoked in @BotFather.
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not token:
        print("Usage: TELEGRAM_BOT_TOKEN=YOUR_TOKEN python ai_monitor_bot.py [admin_user_id]")
        print("   or: python ai_monitor_bot.py <TOKEN_TELEGRAM> [admin_user_id]")
        sys.exit(1)
    admin_env = os.environ.get("ADMIN_USER_ID")
    admin_id = int(admin_env) if admin_env else (int(sys.argv[2]) if len(sys.argv) > 2 else None)

    # Render free keep-alive: health server + self-ping, before polling starts.
    start_keepalive()

    bot = AIMonitorBot(token, admin_id)
    application = bot.build_application()
    # Set up job queue (periodic checks); run_polling() does initialize/start.
    bot._setup_job_queue(application)
    application.run_polling()


if __name__ == "__main__":
    main()
