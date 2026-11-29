# Instagram to Telegram Bot

Worker bot for receiving public Instagram post/reel URLs in Telegram, downloading the best available media with yt-dlp, and publishing it to a Telegram channel.

## Environment variables

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHANNEL_ID`
- `ALLOWED_TELEGRAM_USER_ID`
- `DATABASE_PATH` (default: `/data/queue.db`)
- `DOWNLOAD_DIR` (default: `/tmp/downloads`)

The bot records every received message in SQLite before processing. Duplicate checking is intentionally disabled: every received URL is processed as a separate job.

This tool is intended for content you are authorized to download and republish. Instagram access restrictions, private posts, and Telegram size limits can still prevent delivery.
