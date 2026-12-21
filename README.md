# UniPulse

UniPulse is a Telegram announcement management bot (Python + `python-telegram-bot`).

Current features:
- Loads config from environment variables (`.env` locally, Railway Variables in production)
- Connects to Telegram
- `/start` health check (admin-only, private chat)
- If an **authorized admin** sends a private message to the bot, UniPulse copies that message to all configured groups (silently)
- `/delete` (admin-only, private chat) deletes a broadcast from all groups
  - Reply with `/delete` to the original message you sent to the bot to delete that broadcast
  - Send `/delete` with no reply to delete the most recent broadcast

## Project structure

- `bot.py` - bot entry point and handlers
- `requirements.txt` - Python dependencies
- `.env.example` - example environment variables
- `Procfile` - Railway process definition (`worker`)

## How it works

1. Admin sends an announcement to the bot in a **private chat**.
2. Bot checks if the sender's Telegram user ID is in `ADMIN_IDS`.
3. Bot copies the message to every chat ID in `GROUP_IDS` and stores a local mapping (source message -> group messages).
4. If the admin sends `/delete` (replying to that original message, or with no reply for the latest), the bot deletes the corresponding messages from all groups.

> Note: Group links alone are not enough. The bot must be a member of each target group, and you must configure the group's chat ID.

## Local development

1. Install dependencies (use the existing venv if present):
   ```bash
   ./venv/bin/pip install -r requirements.txt
   ```
2. Create `.env` from `.env.example` and set values:
   ```env
   BOT_TOKEN=your-telegram-bot-token
   ADMIN_IDS=123456789
   GROUP_IDS=-1001111111111,-1002222222222,-1003333333333,-1004444444444,-1005555555555
   ```
3. Run the bot:
   ```bash
   ./venv/bin/python bot.py
   ```
4. In Telegram, open your bot and send `/start`.

## Getting the IDs

### Your admin user ID
- Use a Telegram ID bot (or your own method) to get your numeric user ID.
- Put it in `ADMIN_IDS`.

### Group chat IDs
For each target group:
1. Add your bot to the group.
2. Make sure the bot has permission to send and delete messages.
3. Get the group's chat ID (usually starts with `-100`) using a Telegram ID helper/bot or your preferred method.
4. Put the chat IDs into `GROUP_IDS` (comma-separated).

You can configure multiple IDs as comma-separated values.

## Railway deployment

This bot uses long polling (`run_polling()`), so deploy it as a **worker/background process** (no public web port needed).

### 1. Push to GitHub
Make sure `.env` is **not** committed (already ignored by `.gitignore`).

### 2. Create a Railway project
- Railway: **New Project** -> **Deploy from GitHub Repo**
- Select this repository

### 3. Set Railway Variables
Add these variables in the service:
- `BOT_TOKEN` = your BotFather token
- `ADMIN_IDS` = comma-separated admin Telegram user IDs
- `GROUP_IDS` = comma-separated target group chat IDs

Example:
```text
ADMIN_IDS=123456789
GROUP_IDS=-1001111111111,-1002222222222,-1003333333333,-1004444444444,-1005555555555
```

### 4. Start command / process
This repo includes:
```procfile
worker: python bot.py
```

If you configure manually, use:
```bash
python bot.py
```

### 5. Deploy and verify
Check logs for:
- `UniPulse is starting...`
- `Connected to Telegram as @YourBot`
- `Configured admins: ...`
- `Configured target groups: ...`

Then test:
- DM the bot `/start` (admin-only)
- DM an announcement to the bot (it will be copied to all configured groups)
- Reply to that announcement in the bot chat with `/delete` to remove it from all groups

## Important notes

- Run **only one instance** of this bot per token (polling conflicts if multiple instances poll the same bot).
- The bot must be in every target group and must have permission to post **and delete messages** (needed for `/delete`).
- Telegram Bot API cannot detect when you manually delete a message in your private chat UI, so deletion is done via the `/delete` command.
- Broadcast-to-group message mappings are stored locally in `broadcast_map.json` (or `DATA_FILE` if set). If the app filesystem is ephemeral, old mappings may be lost after restart.
- If your token was exposed, revoke it in BotFather and update `BOT_TOKEN`.

## Render deployment

This bot uses long polling, so deploy it as a **Background Worker** (not a Web Service).

### Option A: Manual setup
1. Push this repo to GitHub (do not commit `.env`).
2. In Render: **New +** -> **Background Worker** -> connect the repo.
3. Settings:
   - **Runtime**: Python
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python -u bot.py`
4. Add Environment Variables:
   - `BOT_TOKEN` = your BotFather token
   - `ADMIN_IDS` = `1287273981,6470805136`
   - `GROUP_IDS` = `-5209181180,-1005648962101,-5387367800,-5574503778,-5575699356`
5. Deploy.

### Option B: Blueprint (`render.yaml`)
This repo includes `render.yaml`. You can use Render Blueprints and then fill in the secret env vars (`BOT_TOKEN`, `ADMIN_IDS`, `GROUP_IDS`) in the Render dashboard.

### Verify
Check logs for:
- `UniPulse is starting...`
- `Connected to Telegram as @UniPulseBot`
- `Configured admins: 2`
- `Configured target groups: 5`

Then DM the bot as an admin and send an announcement — it should broadcast to all 5 groups and return a delivery report.

**Important:** Run only one instance at a time. Multiple polling instances with the same token will conflict.
