"""
Bansos Token Bot (Versi Indonesia)
==================================
Memantau pesan token listrik (bansos token PLN) yang masuk ke bot, lalu:
  1. Parse otomatis: token 20 digit, kWh, nominal (Rp), ID meter.
  2. Simpan ke SQLite (dedupe otomatis per token).
  3. Teruskan sebagai pesan rapi ke chat tujuan (user / channel) di Telegram.

Cara pakai:
  - Teruskan pesan token ke bot ini (dari WhatsApp, SMS, atau chat lain).
  - Atau ketik manual:  /token 1234-5678-9012-3456-7890 50 kWh Rp50.000
  - Cek riwayat:      /riwayat
  - Lihat total:      /total
  - Atur tujuan:      /target

Token bot dibaca dari TELEGRAM_BOT_TOKEN di ~/.hermes/.env,
bisa juga lewat argumen:  python3 bansos_token_bot.py <TOKEN> [admin_id]
"""

import json
import logging
import re
import sqlite3
import sys
from datetime import datetime, time as dtime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "bansos_tokens.db"
CONFIG_PATH = BASE_DIR / "bansos_config.json"
LOG_PATH = BASE_DIR / "bansos_bot.log"
ENV_PATH = Path.home() / ".hermes" / ".env"

logger = logging.getLogger("BansosTokenBot")


# ═══════════════════════════════════════════════════════════════════════════
#  LOGGING
# ═══════════════════════════════════════════════════════════════════════════

def setup_logging() -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s")
    fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


# ═══════════════════════════════════════════════════════════════════════════
#  KONFIGURASI
# ═══════════════════════════════════════════════════════════════════════════

DEFAULT_CONFIG = {
    "auto_forward": True,          # teruskan token baru ke forward_chat_ids
    "auto_reply": True,            # balas di chat asal token masuk
    "forward_chat_ids": [6140185881],  # ID numerik atau @username
    "daily_recap": True,           # kirim rekap harian 08:00
    "daily_recap_time": "08:00",
}


def load_config() -> Dict[str, Any]:
    if CONFIG_PATH.exists():
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        cfg = dict(DEFAULT_CONFIG)
        cfg.update(data)
        return cfg
    cfg = dict(DEFAULT_CONFIG)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def baca_env(path: Path) -> Dict[str, str]:
    """Baca file .env sederhana (KEY=VALUE). Nilai terakhir menang."""
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip().strip("\"'")
    return data


# ═══════════════════════════════════════════════════════════════════════════
#  PARSER TOKEN LISTRIK
# ═══════════════════════════════════════════════════════════════════════════

class TokenParser:
    """Ekstrak token 20 digit + kWh + nominal + ID meter dari teks bebas."""

    @staticmethod
    def parse(text: Optional[str]) -> Optional[Dict[str, Any]]:
        if not text:
            return None
        token = TokenParser._extract_token(text)
        if not token:
            return None
        return {
            "token": token,
            "kwh": TokenParser._extract_kwh(text),
            "nominal": TokenParser._extract_nominal(text),
            "meter_id": TokenParser._extract_meter(text),
            "raw": text.strip()[:500],
        }

    @staticmethod
    def _extract_token(text: str) -> Optional[str]:
        # Format umum: 1234-5678-9012-3456-7890 (boleh tanpa pemisah / pakai spasi)
        m = re.search(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)", text)
        if m:
            return re.sub(r"\D", "", m.group(0))
        m = re.search(r"(?<!\d)\d{20}(?!\d)", text)
        return m.group(0) if m else None

    @staticmethod
    def _extract_meter(text: str) -> Optional[str]:
        m = re.search(r"(?<!\d)\d{11}(?!\d)", text)
        return m.group(0) if m else None

    @staticmethod
    def _extract_kwh(text: str) -> Optional[float]:
        # Pola 1: "50 kWh" / "33,7KWH" (angka sebelum satuan)
        m = re.search(r"(?<!\d)(\d{1,4}(?:[.,]\d{1,3})?)\s*kwh", text, re.IGNORECASE)
        if m:
            try:
                return TokenParser._to_float(m.group(1))
            except ValueError:
                return None
        # Pola 2: "kWh 50" / "kWh: 33,7" (angka setelah satuan)
        m = re.search(r"kwh\s*[:=]?\s*(\d{1,4}(?:[.,]\d{1,3})?)", text, re.IGNORECASE)
        if m:
            try:
                return TokenParser._to_float(m.group(1))
            except ValueError:
                return None
        return None

    @staticmethod
    def _extract_nominal(text: str) -> Optional[int]:
        m = re.search(r"(?:Rp|IDR|RP)\s*([\d.,]+)", text)
        if m:
            try:
                return int(TokenParser._to_float(m.group(1)))
            except ValueError:
                return None
        m = re.search(r"Nominal\s*[:=]?\s*([\d.,]+)", text, re.IGNORECASE)
        if m:
            try:
                return int(TokenParser._to_float(m.group(1)))
            except ValueError:
                return None
        return None

    @staticmethod
    def _to_float(s: str) -> float:
        s = s.strip()
        if "," in s and "." in s:
            # format "1.234,56" -> Indonesia
            return float(s.replace(".", "").replace(",", "."))
        if "," in s:
            parts = s.split(",")
            if len(parts) == 2 and len(parts[1]) == 3:
                return float(parts[0] + parts[1])  # pemisah ribuan
            return float(s.replace(",", "."))
        if "." in s:
            parts = s.split(".")
            if len(parts) == 2 and len(parts[1]) == 3:
                return float(parts[0] + parts[1])  # pemisah ribuan
            return float(s)
        return float(s)

    @staticmethod
    def format_token(token: str) -> str:
        return "-".join(token[i : i + 4] for i in range(0, len(token), 4))


# ═══════════════════════════════════════════════════════════════════════════
#  DATABASE
# ═══════════════════════════════════════════════════════════════════════════

def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tokens (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            token       TEXT UNIQUE NOT NULL,
            kwh         REAL,
            nominal     INTEGER,
            meter_id    TEXT,
            sumber      TEXT,
            teks_mentah TEXT,
            diparse     TEXT NOT NULL,
            diteruskan  INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_tokens_token ON tokens(token);
        CREATE INDEX IF NOT EXISTS idx_tokens_diparse ON tokens(diparse);
        """
    )
    conn.commit()
    conn.close()


# ═══════════════════════════════════════════════════════════════════════════
#  BOT
# ═══════════════════════════════════════════════════════════════════════════

class BansosTokenBot:
    def __init__(self, token: str, admin_id: Optional[int] = None):
        self.token = token
        self.admin_id = admin_id
        self.cfg = load_config()
        self._started_at = datetime.now()
        init_db()

    # ── Utilitas DB ──────────────────────────────────────────────────────

    def _simpan(self, parsed: Dict[str, Any], sumber: str) -> bool:
        """Simpan token baru. Return True jika baru (bukan duplikat)."""
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            """INSERT OR IGNORE INTO tokens (token, kwh, nominal, meter_id, sumber, teks_mentah, diparse)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                parsed["token"],
                parsed.get("kwh"),
                parsed.get("nominal"),
                parsed.get("meter_id"),
                sumber,
                parsed.get("raw", ""),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
        is_new = cur.rowcount > 0
        conn.close()
        return is_new

    def _tandai_diteruskan(self, token: str) -> None:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE tokens SET diteruskan=1 WHERE token=?", (token,))
        conn.commit()
        conn.close()

    def _riwayat(self, limit: int = 10) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM tokens ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def _total(self) -> Dict[str, Any]:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT COUNT(*) AS jml, COALESCE(SUM(kwh),0) AS kwh, "
            "COALESCE(SUM(nominal),0) AS nominal FROM tokens"
        ).fetchone()
        conn.close()
        return dict(row)

    def _hapus(self, token: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("DELETE FROM tokens WHERE token=?", (token,))
        conn.commit()
        ok = cur.rowcount > 0
        conn.close()
        return ok

    # ── Format pesan ─────────────────────────────────────────────────────

    @staticmethod
    def _format_rupiah(n: Optional[int]) -> str:
        if not n:
            return "-"
        return f"Rp {n:,.0f}".replace(",", ".")

    def _format_token(self, p: Dict[str, Any]) -> str:
        baris = [
            "⚡ *TOKEN LISTRIK DITERIMA*",
            "━━━━━━━━━━━━━━━━━━",
            f"🔢 Token: `{TokenParser.format_token(p['token'])}`",
        ]
        if p.get("kwh") is not None:
            kwh = f"{p['kwh']:g}".replace(".", ",")
            baris.append(f"⚡ kWh: {kwh}")
        if p.get("nominal") is not None:
            baris.append(f"💵 Nominal: {self._format_rupiah(p['nominal'])}")
        if p.get("meter_id"):
            baris.append(f"🔌 ID Meter: {p['meter_id']}")
        baris.append(f"🕒 Tersimpan: {datetime.now().strftime('%d-%m-%Y %H:%M')}")
        return "\n".join(baris)

    @staticmethod
    def _sumber(update: Update) -> str:
        chat = update.effective_chat
        if chat is None:
            return "Tidak diketahui"
        if chat.type in ("group", "supergroup", "channel"):
            return chat.title or chat.type
        return "Chat pribadi"

    def _is_admin(self, update: Update) -> bool:
        if self.admin_id is None:
            return True
        user = update.effective_user
        return bool(user and user.id == self.admin_id)

    # ── Handlers ─────────────────────────────────────────────────────────

    async def _cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        teks = (
            "👋 Halo! Aku *Bansos Token Bot*.\n\n"
            "Kirim/teruskan pesan berisi *token listrik* (bansos token PLN) ke sini, "
            "nanti otomatis: di-parse, disimpan, dan diteruskan ke chat tujuanmu.\n\n"
            "Perintah:\n"
            "• /token <20 digit> [kwh] [Rp nominal] — input manual\n"
            "• /riwayat [N] — daftar token terakhir\n"
            "• /total — total kWh & nominal tersimpan\n"
            "• /hapus <token> — hapus token\n"
            "• /target — atur chat tujuan teruskan\n"
            "• /status — status bot"
        )
        await update.message.reply_text(teks, parse_mode="Markdown")

    async def _cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await self._cmd_start(update, ctx)

    async def _cmd_token(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self._is_admin(update):
            await update.message.reply_text("⛔ Perintah ini khusus admin bot.")
            return
        args = " ".join(ctx.args or [])
        if not args:
            await update.message.reply_text(
                "Format: `/token 1234-5678-9012-3456-7890 [50 kWh] [Rp50.000]`",
                parse_mode="Markdown",
            )
            return
        parsed = TokenParser.parse(args)
        if not parsed:
            await update.message.reply_text("❌ Token 20 digit tidak ditemukan di pesan itu.")
            return
        baru = self._simpan(parsed, sumber="Input manual")
        pesan = self._format_token(parsed)
        if baru and self.cfg.get("auto_forward"):
            for cid in self.cfg["forward_chat_ids"]:
                try:
                    await ctx.bot.send_message(chat_id=cid, text=pesan, parse_mode="Markdown")
                except Exception as e:
                    logger.error(f"Gagal kirim ke {cid}: {e}")
        await update.message.reply_text(
            pesan + ("\n\n✅ Tersimpan & diteruskan." if baru else "\n\n♻️ Sudah pernah tersimpan (duplikat)."),
            parse_mode="Markdown",
        )

    async def _cmd_riwayat(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self._is_admin(update):
            await update.message.reply_text("⛔ Perintah ini khusus admin bot.")
            return
        limit = 10
        if ctx.args:
            try:
                limit = max(1, min(50, int(ctx.args[0])))
            except ValueError:
                pass
        rows = self._riwayat(limit)
        if not rows:
            await update.message.reply_text("📭 Belum ada token tersimpan.")
            return
        baris = [f"📋 *{len(rows)} Token Terakhir*", ""]
        for r in rows:
            kwh = f"{r['kwh']:g} kWh" if r["kwh"] is not None else "kWh -"
            nominal = self._format_rupiah(r["nominal"]) if r["nominal"] else "-"
            waktu = r["diparse"][:16].replace("T", " ")
            baris.append(
                f"• `{TokenParser.format_token(r['token'])}`\n"
                f"  {kwh} | {nominal}\n"
                f"  🕒 {waktu}"
            )
        await update.message.reply_text("\n".join(baris), parse_mode="Markdown")

    async def _cmd_total(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self._is_admin(update):
            await update.message.reply_text("⛔ Perintah ini khusus admin bot.")
            return
        t = self._total()
        await update.message.reply_text(
            f"📊 *Rekap Token Tersimpan*\n"
            f"Jumlah token: {t['jml']}\n"
            f"Total kWh: {t['kwh']:g} kWh\n"
            f"Total nominal: {self._format_rupiah(int(t['nominal']))}",
            parse_mode="Markdown",
        )

    async def _cmd_hapus(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self._is_admin(update):
            await update.message.reply_text("⛔ Perintah ini khusus admin bot.")
            return
        args = " ".join(ctx.args or []).replace("-", "").replace(" ", "")
        if not args:
            await update.message.reply_text("Format: `/hapus <20 digit token>`", parse_mode="Markdown")
            return
        if self._hapus(args):
            await update.message.reply_text("🗑️ Token dihapus.")
        else:
            await update.message.reply_text("⚠️ Token tidak ditemukan.")

    async def _cmd_target(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not self._is_admin(update):
            await update.message.reply_text("⛔ Perintah ini khusus admin bot.")
            return
        if not ctx.args:
            daftar = "\n".join(f"• {c}" for c in self.cfg["forward_chat_ids"]) or "• (kosong)"
            await update.message.reply_text(
                f"🎯 *Target teruskan*\n{daftar}\n\n"
                f"Status auto_forward: {'ON' if self.cfg.get('auto_forward') else 'OFF'}\n\n"
                "Cara set:\n"
                "`/target off` — matikan teruskan otomatis\n"
                "`/target on` — hidupkan\n"
                "`/target @channel 123456789` — ganti daftar tujuan\n"
                "`/target +@channel` — tambah satu tujuan",
                parse_mode="Markdown",
            )
            return
        a = ctx.args[0].lower()
        if a == "off":
            self.cfg["auto_forward"] = False
        elif a == "on":
            self.cfg["auto_forward"] = True
        elif a.startswith("+"):
            target = a[1:]
            self.cfg["auto_forward"] = True
            if target not in self.cfg["forward_chat_ids"]:
                self.cfg["forward_chat_ids"].append(self._coerce_id(target))
        else:
            self.cfg["auto_forward"] = True
            self.cfg["forward_chat_ids"] = [self._coerce_id(x) for x in ctx.args]
        save_config(self.cfg)
        daftar = "\n".join(f"• {c}" for c in self.cfg["forward_chat_ids"])
        await update.message.reply_text(
            f"✅ Target diperbarui:\n{daftar}\n(auto_forward: {'ON' if self.cfg['auto_forward'] else 'OFF'})"
        )

    @staticmethod
    def _coerce_id(v: str) -> Any:
        v = v.strip()
        if v.startswith("@"):
            return v
        try:
            return int(v)
        except ValueError:
            return v

    async def _cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        t = self._total()
        up = datetime.now() - self._started_at
        jam = int(up.total_seconds() // 3600)
        mnt = int((up.total_seconds() % 3600) // 60)
        await update.message.reply_text(
            f"🟢 *Bot aktif*\n"
            f"Uptime: {jam}j {mnt}m\n"
            f"Token tersimpan: {t['jml']}\n"
            f"Target: {', '.join(str(c) for c in self.cfg['forward_chat_ids'])}\n"
            f"Auto forward: {'ON' if self.cfg.get('auto_forward') else 'OFF'}",
            parse_mode="Markdown",
        )

    async def _on_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        if not msg or not msg.text:
            return
        parsed = TokenParser.parse(msg.text)
        if not parsed:
            return  # bukan pesan token, abaikan diam-diam

        sumber = self._sumber(update)
        baru = self._simpan(parsed, sumber=sumber)
        logger.info(f"Token {parsed['token']} dari {sumber} -> {'BARU' if baru else 'DUPLIKAT'}")

        if not baru:
            if self.cfg.get("auto_reply") and update.effective_chat and update.effective_chat.type != "channel":
                try:
                    await msg.reply_text("♻️ Token ini sudah pernah tersimpan (duplikat diabaikan).")
                except Exception:
                    pass
            return

        pesan = self._format_token(parsed)

        if self.cfg.get("auto_forward"):
            berhasil = False
            for cid in self.cfg["forward_chat_ids"]:
                try:
                    await ctx.bot.send_message(chat_id=cid, text=pesan, parse_mode="Markdown")
                    berhasil = True
                except Exception as e:
                    logger.error(f"Gagal kirim ke {cid}: {e}")
            if berhasil:
                self._tandai_diteruskan(parsed["token"])

        if self.cfg.get("auto_reply") and update.effective_chat and update.effective_chat.type != "channel":
            try:
                await msg.reply_text(
                    pesan + "\n\n✅ Tersimpan & diteruskan.",
                    parse_mode="Markdown",
                )
            except Exception:
                pass

    # ── Job harian ───────────────────────────────────────────────────────

    async def _job_recap(self, context: ContextTypes.DEFAULT_TYPE):
        if not self.cfg.get("daily_recap", True):
            return
        hari_ini = datetime.now().date().isoformat()
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM tokens WHERE date(diparse)=? ORDER BY id", (hari_ini,)
        ).fetchall()
        conn.close()
        if not rows:
            return
        total_kwh = sum((r["kwh"] or 0) for r in rows)
        total_nom = sum((r["nominal"] or 0) for r in rows)
        baris = [f"📋 *Rekap Token Hari Ini* ({datetime.now().strftime('%d-%m-%Y')})", ""]
        for r in rows:
            kwh = f"{r['kwh']:g} kWh" if r["kwh"] is not None else "-"
            nominal = self._format_rupiah(r["nominal"]) if r["nominal"] else "-"
            baris.append(f"• `{TokenParser.format_token(r['token'])}` — {kwh} | {nominal}")
        baris.append("")
        baris.append(f"Total: {len(rows)} token | {total_kwh:g} kWh | {self._format_rupiah(int(total_nom))}")
        pesan = "\n".join(baris)
        for cid in self.cfg["forward_chat_ids"]:
            try:
                await context.bot.send_message(chat_id=cid, text=pesan, parse_mode="Markdown")
            except Exception as e:
                logger.error(f"Rekap gagal ke {cid}: {e}")

    # ── Build & run ──────────────────────────────────────────────────────

    def build_application(self) -> Application:
        app = Application.builder().token(self.token).build()
        app.add_handler(CommandHandler("start", self._cmd_start))
        app.add_handler(CommandHandler("help", self._cmd_help))
        app.add_handler(CommandHandler("token", self._cmd_token))
        app.add_handler(CommandHandler("riwayat", self._cmd_riwayat))
        app.add_handler(CommandHandler("total", self._cmd_total))
        app.add_handler(CommandHandler("hapus", self._cmd_hapus))
        app.add_handler(CommandHandler("target", self._cmd_target))
        app.add_handler(CommandHandler("status", self._cmd_status))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text))
        return app

    def _setup_jobs(self, application: Application) -> None:
        try:
            jam, mnt = self.cfg.get("daily_recap_time", "08:00").split(":")
            tz = datetime.now().astimezone().tzinfo
            application.job_queue.run_daily(
                self._job_recap,
                time=dtime(int(jam), int(mnt), tzinfo=tz),
            )
            logger.info(f"Rekap harian terjadwal pukul {jam}:{mnt} ({tz})")
        except Exception as e:
            logger.warning(f"Gagal menjadwalkan rekap harian: {e}")


def main() -> None:
    setup_logging()
    env = baca_env(ENV_PATH)
    token = env.get("TELEGRAM_BOT_TOKEN")
    if not token and len(sys.argv) > 1:
        token = sys.argv[1]
    if not token:
        print("Token tidak ditemukan. Set TELEGRAM_BOT_TOKEN di ~/.hermes/.env atau kirim via argumen.")
        sys.exit(1)

    admin_id = None
    if len(sys.argv) > 2:
        try:
            admin_id = int(sys.argv[2])
        except ValueError:
            pass
    elif env.get("TELEGRAM_ALLOWED_USERS"):
        try:
            admin_id = int(env["TELEGRAM_ALLOWED_USERS"].split(",")[0].strip())
        except ValueError:
            pass

    bot = BansosTokenBot(token, admin_id)
    application = bot.build_application()
    bot._setup_jobs(application)
    logger.info("Bansos Token Bot aktif (long polling).")
    application.run_polling()


if __name__ == "__main__":
    main()