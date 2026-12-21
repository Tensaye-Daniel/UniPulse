"""
UniPulse - Telegram announcement management bot.

What this bot does (current version):
- Loads configuration from environment variables / .env
- Connects to Telegram using BOT_TOKEN
- Lets authorized admins send an announcement privately to the bot
- Copies that announcement to all configured target groups
- Replies with a delivery report

Environment variables:
- BOT_TOKEN: Telegram bot token from BotFather
- ADMIN_IDS: comma-separated Telegram user IDs allowed to broadcast
- GROUP_IDS: comma-separated Telegram group/chat IDs to receive announcements
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# Basic logs help you see what the bot is doing in local terminal/Railway logs.
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("unipulse")
# Hide noisy low-level HTTP logs (they can include request details).
logging.getLogger("httpx").setLevel(logging.WARNING)


def parse_id_list(raw_value: str) -> list[int]:
    """Parse comma/semicolon-separated IDs into a list of integers.

    Example:
        "-100111,-100222,123456789" -> [-100111, -100222, 123456789]

    Why this helper exists:
    - Environment variables are plain text.
    - Telegram chat/user IDs are integers.
    """
    ids: list[int] = []
    for part in raw_value.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            logger.warning("Skipping invalid ID value in config: %r", part)
    return ids


def load_config() -> tuple[Path, str, list[int], list[int]]:
    """Load bot configuration.

    We load .env from the project folder (next to this file) so running the bot
    works from any current working directory.
    """
    env_path = Path(__file__).resolve().parent / ".env"
    # override=False lets real environment variables (e.g. Railway Variables)
    # take precedence over local .env values when both exist.
    load_dotenv(dotenv_path=env_path, override=False)

    token = (os.getenv("BOT_TOKEN") or "").strip()
    admin_ids = parse_id_list(os.getenv("ADMIN_IDS", ""))
    group_ids = parse_id_list(os.getenv("GROUP_IDS", ""))

    return env_path, token, admin_ids, group_ids


def is_admin(user_id: int | None, admin_ids: list[int]) -> bool:
    """Return True when the sender is an authorized admin."""
    return user_id is not None and user_id in admin_ids


def format_id_list(ids: list[int]) -> str:
    """Format IDs for display in messages/logs."""
    return ", ".join(str(i) for i in ids) if ids else "(none)"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Health check / onboarding command."""
    message = update.effective_message
    user = update.effective_user
    if not message:
        return

    name = user.first_name if user and user.first_name else "there"
    user_id = user.id if user else None
    admin_ids: list[int] = context.bot_data["admin_ids"]
    group_ids: list[int] = context.bot_data["group_ids"]

    if is_admin(user_id, admin_ids):
        await message.reply_text(
            f"Hi {name}! UniPulse is online.\n\n"
            "You are authorized as an admin.\n"
            "Send me an announcement here (private chat) and I will copy it to all configured groups.\n\n"
            f"Configured groups: {len(group_ids)}\n"
            "Commands: /start, /help, /chatid, /status"
        )
        return

    # Helpful setup response: shows the user's ID so they can add it to ADMIN_IDS.
    await message.reply_text(
        f"Hi {name}! UniPulse is online.\n\n"
        "You are not authorized to broadcast announcements.\n"
        f"Your Telegram ID: {user_id}\n\n"
        "If you should be an admin, add your ID to ADMIN_IDS in the environment/.env."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Explain how to use the bot."""
    message = update.effective_message
    if not message:
        return

    await message.reply_text(
        "UniPulse help\n\n"
        "1) Add the bot to your target groups.\n"
        "2) In each group, send /chatid to get the group ID.\n"
        "3) Set ADMIN_IDS and GROUP_IDS in your environment (.env locally, Railway Variables in production).\n"
        "4) As an admin, send a private message to this bot. It will be copied to all configured groups.\n\n"
        "Commands:\n"
        "/start - check if bot is running\n"
        "/help - show this help\n"
        "/chatid - show current chat ID (useful in groups)\n"
        "/status - show configuration status (admins only)"
    )


async def chatid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the current chat ID.

    This is useful during setup:
    - DM the bot to see your personal user/chat ID
    - Send /chatid inside a group to get the group's ID (usually starts with -100)
    """
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat:
        return

    lines = [
        "Chat info",
        f"Chat ID: {chat.id}",
        f"Chat type: {chat.type}",
    ]
    if chat.title:
        lines.append(f"Title: {chat.title}")
    if user:
        lines.append(f"Your user ID: {user.id}")

    await message.reply_text("\n".join(lines))


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show configuration status (admin-only)."""
    message = update.effective_message
    user = update.effective_user
    if not message:
        return

    admin_ids: list[int] = context.bot_data["admin_ids"]
    group_ids: list[int] = context.bot_data["group_ids"]
    user_id = user.id if user else None

    if not is_admin(user_id, admin_ids):
        await message.reply_text("You are not authorized to view bot status.")
        return

    await message.reply_text(
        "UniPulse status\n\n"
        f"Authorized admins: {len(admin_ids)}\n"
        f"Admin IDs: {format_id_list(admin_ids)}\n"
        f"Target groups: {len(group_ids)}\n"
        f"Group IDs: {format_id_list(group_ids)}\n\n"
        "To broadcast: send a private message (text/photo/video/document etc.) to this bot."
    )


async def handle_private_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Broadcast a private admin message to all configured groups.

    We use copy_message so the bot can forward announcements of many types
    (text, photos, videos, documents, etc.) without manually handling each one.
    """
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not chat or not user:
        return

    admin_ids: list[int] = context.bot_data["admin_ids"]
    group_ids: list[int] = context.bot_data["group_ids"]

    # Safety check: only configured admins can broadcast.
    if not is_admin(user.id, admin_ids):
        await message.reply_text(
            "You are not authorized to send announcements.\n"
            f"Your Telegram ID: {user.id}"
        )
        return

    if not group_ids:
        await message.reply_text(
            "No target groups are configured yet.\n\n"
            "Add GROUP_IDS to your environment (comma-separated chat IDs), then try again.\n"
            "Tip: add the bot to a group and send /chatid there to get the group ID."
        )
        return

    # Broadcast to each configured group and collect per-group results.
    results: list[tuple[int, bool, str]] = []
    for group_id in group_ids:
        try:
            await context.bot.copy_message(
                chat_id=group_id,
                from_chat_id=chat.id,
                message_id=message.message_id,
            )
            results.append((group_id, True, "sent"))
        except TelegramError as exc:
            # Keep the error short for the admin report; full details go to logs.
            logger.warning("Failed to send announcement to %s: %s", group_id, exc)
            results.append((group_id, False, type(exc).__name__))
        except Exception as exc:  # pragma: no cover - defensive safety net
            logger.exception("Unexpected error while sending to %s", group_id)
            results.append((group_id, False, type(exc).__name__))

    sent_count = sum(1 for _, ok, _ in results if ok)
    total = len(results)

    report_lines = ["Delivery report", ""]
    for group_id, ok, status_text in results:
        icon = "✅" if ok else "❌"
        report_lines.append(f"{icon} {group_id} — {status_text}")

    report_lines.append("")
    report_lines.append(f"Result: {sent_count}/{total} groups received the announcement.")

    if sent_count == 0:
        report_lines.append("Check that the bot is in each group and has permission to post messages.")
    elif sent_count < total:
        report_lines.append("Some groups failed. Check bot membership/permissions and the group IDs.")

    await message.reply_text("\n".join(report_lines))


async def handle_non_private_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ignore normal group messages.

    We only act on commands in groups (like /chatid). Regular group chatter is ignored
    so the bot doesn't spam groups.
    """
    return


async def on_startup(app: Application) -> None:
    """Run once after the bot connects, to confirm the token/config works."""
    me = await app.bot.get_me()
    admin_ids: list[int] = app.bot_data.get("admin_ids", [])
    group_ids: list[int] = app.bot_data.get("group_ids", [])

    logger.info("Connected to Telegram as @%s", me.username)
    logger.info("Configured admins: %d", len(admin_ids))
    logger.info("Configured target groups: %d", len(group_ids))

    if not admin_ids:
        logger.warning(
            "ADMIN_IDS is empty. The bot will refuse broadcasts until you configure admin IDs."
        )
    if not group_ids:
        logger.warning(
            "GROUP_IDS is empty. Admin broadcasts will fail until you configure target group IDs."
        )


def main() -> None:
    """Start the bot."""
    env_path, token, admin_ids, group_ids = load_config()

    if not token:
        raise RuntimeError(
            "BOT_TOKEN is missing. Add it to your environment or .env file.\n"
            f"Expected .env at: {env_path}\n"
            "Example:\n"
            "BOT_TOKEN=your-telegram-bot-token"
        )

    app: Application = ApplicationBuilder().token(token).post_init(on_startup).build()

    # Store config in bot_data so handlers can access it.
    app.bot_data["admin_ids"] = admin_ids
    app.bot_data["group_ids"] = group_ids
    app.bot_data["env_path"] = str(env_path)

    # Commands
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("chatid", chatid))
    app.add_handler(CommandHandler("status", status))

    # Private non-command messages from admins are treated as announcements to broadcast.
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_private_message)
    )

    # Optional: silently ignore non-command messages in groups/channels.
    app.add_handler(
        MessageHandler((filters.ChatType.GROUPS | filters.ChatType.CHANNEL) & ~filters.COMMAND, handle_non_private_message)
    )

    print("UniPulse is starting... Press Ctrl+C to stop.")
    print(f"Loaded config from: {env_path}")
    print(f"Admins configured: {len(admin_ids)}")
    print(f"Target groups configured: {len(group_ids)}")

    # Polling is simple for local development and works as a Railway worker process.
    # Important: run only ONE instance with the same token.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
