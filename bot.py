import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import psycopg
import requests
from flask import Flask, jsonify, request

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHANNEL_ID = os.environ["TELEGRAM_CHANNEL_ID"]
ALLOWED_USER_ID = int(os.environ["ALLOWED_TELEGRAM_USER_ID"])
DATABASE_URL = os.environ["DATABASE_URL"]
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "")
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "/tmp/downloads"))
URL_RE = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|p|tv)/[^\s]+", re.I)
app = Flask(__name__)


def db():
    return psycopg.connect(DATABASE_URL, connect_timeout=10)


def telegram(method, payload=None, files=None, timeout=300):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    response = requests.post(url, data=payload or {}, files=files, timeout=timeout)
    response.raise_for_status()
    return response.json()


def send_text(chat_id, text):
    telegram("sendMessage", {"chat_id": chat_id, "text": text})


def enqueue(url, chat_id):
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO instagram_jobs (url, chat_id) VALUES (%s, %s) RETURNING id", (url, chat_id))
            return cur.fetchone()[0]


def claim_job():
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                WITH picked AS (
                    SELECT id FROM instagram_jobs
                    WHERE status IN ('queued','retry') AND attempts < 6
                    ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1
                )
                UPDATE instagram_jobs j
                SET status='processing', attempts=j.attempts+1, updated_at=NOW()
                FROM picked WHERE j.id=picked.id
                RETURNING j.id, j.url, j.chat_id, j.attempts
            """)
            row = cur.fetchone()
            conn.commit()
            return row


def finish(job_id, status, error=None):
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE instagram_jobs SET status=%s, error=%s, updated_at=NOW() WHERE id=%s", (status, error, job_id))
            conn.commit()


def download(url, folder):
    folder.mkdir(parents=True, exist_ok=True)
    cmd = ["yt-dlp", "--yes-playlist", "--restrict-filenames", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "-o", str(folder / "%(playlist_index|)s-%(id)s.%(ext)s"), url]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-1200:] or "Instagram download failed")
    files = sorted(p for p in folder.iterdir() if p.is_file())
    if not files:
        raise RuntimeError("No media file was downloaded")
    return files


def publish(files):
    # Telegram media groups accept at most 10 items. Send each carousel as a group.
    for start in range(0, len(files), 10):
        batch = files[start:start + 10]
        media = []
        handles = {}
        for index, path in enumerate(batch):
            key = f"file{index}"
            handles[key] = path.open("rb")
            kind = "photo" if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"} else "video"
            media.append({"type": kind, "media": f"attach://{key}"})
        payload = {"chat_id": CHANNEL_ID, "media": __import__("json").dumps(media)}
        try:
            telegram("sendMediaGroup", payload, handles, timeout=300)
        finally:
            for handle in handles.values():
                handle.close()


def process_loop():
    while True:
        job = claim_job()
        if not job:
            time.sleep(1)
            continue
        job_id, url, chat_id, attempts = job
        folder = Path(tempfile.mkdtemp(prefix=f"job-{job_id}-", dir=DOWNLOAD_DIR))
        try:
            media = download(url, folder)
            publish(media)
            finish(job_id, "published")
            send_text(chat_id, "تم التنزيل بالجزيرة ✅")
        except Exception as exc:
            message = str(exc)[:700]
            if attempts < 6:
                finish(job_id, "retry", message)
                send_text(chat_id, "تعذر النشر مؤقتًا؛ تم حفظ الرابط وإعادة المحاولة تلقائيًا.")
            else:
                finish(job_id, "failed", message)
                send_text(chat_id, "فشل نشر الرابط بعد استنفاد المحاولات.")
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def keep_awake_loop():
    while True:
        time.sleep(600)
        try:
            with db() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1 FROM instagram_jobs WHERE status IN ('queued','retry','processing') LIMIT 1")
                    active = cur.fetchone() is not None
            if active and PUBLIC_URL:
                requests.get(PUBLIC_URL + "/health", timeout=15)
        except Exception:
            pass


@app.get("/health")
def health():
    return jsonify({"ok": True})


@app.post("/telegram/webhook")
def webhook():
    update = request.get_json(silent=True) or {}
    message = update.get("message") or {}
    user = message.get("from") or {}
    chat = message.get("chat") or {}
    if user.get("id") != ALLOWED_USER_ID:
        return jsonify({"ok": True})
    text = message.get("text", "")
    match = URL_RE.search(text)
    if not match:
        send_text(chat.get("id"), "أرسل رابط Instagram Reel أو Post صالحًا.")
        return jsonify({"ok": True})
    job_id = enqueue(match.group(0).rstrip(".,)"), chat["id"])
    send_text(chat["id"], f"تم استلام الرابط #{job_id} وجارٍ التنزيل...")
    return jsonify({"ok": True})


def main():
    threading.Thread(target=process_loop, daemon=True).start()
    threading.Thread(target=keep_awake_loop, daemon=True).start()
    if PUBLIC_URL:
        telegram("setWebhook", {"url": PUBLIC_URL + "/telegram/webhook", "drop_pending_updates": "false"})
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))


if __name__ == "__main__":
    main()
