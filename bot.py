import asyncio
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

URL_RE = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|p|tv)/[^\s]+", re.I)
DB_PATH = os.getenv("DATABASE_PATH", "/data/queue.db")
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "/tmp/downloads"))
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHANNEL_ID = os.environ["TELEGRAM_CHANNEL_ID"]
ALLOWED_USER_ID = int(os.environ["ALLOWED_TELEGRAM_USER_ID"])


def db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, chat_id INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    return conn


def add_job(url: str, chat_id: int) -> int:
    with db() as conn:
        cur = conn.execute("INSERT INTO jobs(url, chat_id, status) VALUES (?, ?, 'queued')", (url, chat_id))
        return int(cur.lastrowid)


def next_job():
    with db() as conn:
        row = conn.execute("SELECT id, url, chat_id, attempts FROM jobs WHERE status IN ('queued','retry') ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        conn.execute("UPDATE jobs SET status='processing', attempts=attempts+1 WHERE id=?", (row[0],))
        conn.commit()
        return row


def finish(job_id: int, status: str, error: str | None = None):
    with db() as conn:
        conn.execute("UPDATE jobs SET status=?, error=? WHERE id=?", (status, error, job_id))
        conn.commit()


def download(url: str, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    cmd = ["yt-dlp", "--no-playlist", "--restrict-filenames", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "-o", str(folder / "%(id)s.%(ext)s"), url]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-1200:] or "Instagram download failed")
    files = sorted(p for p in folder.iterdir() if p.is_file())
    if not files:
        raise RuntimeError("No media file was downloaded")
    return files


async def send_media(app: Application, files: list[Path], caption: str):
    for path in files:
        if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            with path.open("rb") as f:
                await app.bot.send_photo(chat_id=CHANNEL_ID, photo=f, caption=caption if path == files[0] else None)
        else:
            with path.open("rb") as f:
                await app.bot.send_video(chat_id=CHANNEL_ID, video=f, caption=caption if path == files[0] else None, supports_streaming=True, read_timeout=300, write_timeout=300)


async def worker(app: Application):
    while True:
        job = next_job()
        if not job:
            await asyncio.sleep(1)
            continue
        job_id, url, chat_id, attempts = job
        folder = Path(tempfile.mkdtemp(prefix=f"job-{job_id}-", dir=DOWNLOAD_DIR))
        try:
            files = await asyncio.to_thread(download, url, folder)
            await send_media(app, files, "")
            finish(job_id, "published")
            await app.bot.send_message(chat_id=chat_id, text="تم التنزيل بالجزيرة ✅")
        except Exception as exc:
            if attempts < 5:
                finish(job_id, "retry", str(exc))
                await app.bot.send_message(chat_id=chat_id, text=f"تعذر النشر مؤقتًا، ستتم إعادة المحاولة تلقائيًا.\nالسبب: {str(exc)[:500]}")
            else:
                finish(job_id, "failed", str(exc))
                await app.bot.send_message(chat_id=chat_id, text=f"فشل نشر الرابط بعد عدة محاولات.\nالسبب: {str(exc)[:700]}")
        finally:
            shutil.rmtree(folder, ignore_errors=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user and update.effective_user.id == ALLOWED_USER_ID:
        await update.message.reply_text("أرسل رابط Instagram Reel أو Post.")


async def receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != ALLOWED_USER_ID or not update.message:
        return
    text = update.message.text or ""
    match = URL_RE.search(text)
    if not match:
        await update.message.reply_text("أرسل رابط Instagram Reel أو Post صالحًا.")
        return
    job_id = add_job(match.group(0).rstrip(".,)"), update.effective_chat.id)
    await update.message.reply_text(f"تم استلام الرابط #{job_id} وجارٍ التنزيل...")


async def post_init(app: Application):
    db()
    asyncio.create_task(worker(app))


def main():
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive))
    app.run_polling(drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
