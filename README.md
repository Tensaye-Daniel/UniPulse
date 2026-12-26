# UniPulse

UniPulse is a simple Telegram bot for sending announcements to multiple groups.

It is designed so admins can just message the bot in private chat — no formatting or special commands required for normal announcements.

## What it does

- Only **authorized admins** can use the bot (configured by Telegram user ID).
- When an admin sends a message to the bot in **private chat**, UniPulse copies it to all configured groups.
- Admins can also send to **specific group(s)** with `/send` (e.g. just one group, or a chosen subset).
- After sending, the bot replies with a delivery report (which groups succeeded/failed).
- Admins can delete a broadcast from the groups it was sent to using `/delete`.

## Quick start (for admins)

1. Open the bot in Telegram (private chat).
2. Send `/start` to see the help.
3. Send your announcement (text, photo, video, document, forward, etc.).
4. The bot copies it to all configured groups and replies with the result.

### Commands

- `/start` or `/help` — show instructions
- `/groups` — show target groups with numbers (for `/send`)
- `/status` — show bot status and the list of target groups
- `/id` — show your Telegram user ID
- `/send` — send to specific group(s)
- `/delete` — delete a broadcast

### How to send to specific groups

Run `/groups` to see the numbered list of configured groups, then use `/send`:

- **One group:** reply to a message with `/send 1` (copies that message to group 1), or send `/send 2 Your message here`.
- **Multiple groups:** `/send 1,3 Your message here` or reply to a message with `/send 1,3`.
- **All groups:** `/send all Your message here` or reply with `/send all`.

You can also use group IDs directly instead of numbers (e.g. `/send -1001234567890 Hello`).

### How to delete an announcement

- **Delete a specific broadcast:** reply to the original message you sent to the bot with `/delete`
- **Delete the latest broadcast:** send `/delete` (not as a reply)

> Telegram can't detect when you manually delete a message in your chat, so deletion is done with the `/delete` command.

## Setup (for the bot owner)

### 1. Install dependencies

```bash
./venv/bin/pip install -r requirements.txt
```

### 2. Configure environment

Create a `.env` file (or set environment variables on your host):

```env
BOT_TOKEN=your-telegram-bot-token
ADMIN_IDS=123456789,987654321
GROUP_IDS=-1001111111111,-1002222222222,-1003333333333
```

See `.env.example` for the full template.

### 3. Get the required IDs

#### Admin user IDs
- Add the person as an admin in `ADMIN_IDS` (comma-separated Telegram user IDs).
- They can confirm their ID by sending `/id` to the bot after they have access.

#### Group chat IDs
For each target group:
1. Add the bot to the group.
2. Give the bot permission to **send messages** and **delete messages**.
3. Get the group chat ID (usually starts with `-100`).
4. Add it to `GROUP_IDS` (comma-separated).

### 4. Run the bot

```bash
./venv/bin/python bot.py
```

You should see logs like:
- `UniPulse is starting...`
- `Connected to Telegram as @YourBot`
- `Configured admins: ...`
- `Configured target groups: ...`

## Deployment notes

### Railway
This bot uses long polling, so run it as a **worker/background process** (no web port needed).

Set these variables in Railway:
- `BOT_TOKEN`
- `ADMIN_IDS`
- `GROUP_IDS`

Start command:
```bash
python bot.py
```

`Procfile` is included (`worker: python bot.py`).

### Render
Deploy as a **Background Worker** (not a Web Service).

- Build command: `pip install -r requirements.txt`
- Start command: `python -u bot.py`

This repo also includes `render.yaml` for Blueprint setup (you still need to fill in the env vars in Render).

## Troubleshooting

- **Bot doesn't respond:** make sure you're an admin (your ID is in `ADMIN_IDS`) and you're messaging the bot in a private chat.
- **"No target groups are configured":** set `GROUP_IDS`.
- **Some groups fail to receive messages:** confirm the bot is in the group and has permission to post.
- **`/delete` fails for some groups:** the bot needs permission to delete messages. Also, it can only delete broadcasts it still has saved.
- **After restart, old broadcasts can't be deleted:** the mapping is stored in `broadcast_map.json` (or `DATA_FILE`). On ephemeral filesystems this may be lost after redeploy/restart.

## Important notes

- Run **only one instance** of this bot per token. Multiple polling instances will conflict.
- If your bot token was exposed, revoke it in BotFather and update `BOT_TOKEN`.
- Broadcast history is stored locally in `broadcast_map.json` by default.
