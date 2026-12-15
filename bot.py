"""
UniPulse - Telegram announcement management bot.

Behavior:
- Only configured admins can send private messages to the bot.
- When an admin sends a message, the bot copies it to all configured groups.
- Non-admin messages are ignored.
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
    """Parse comma/semicolon-separated IDs into a list of integers."""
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
    """Load bot configuration from environment / .env."""
    env_path = Path(__file__).resolve().parent / ".env"
    # override=False lets Railway/host environment variables take precedence.
    load_dotenv(dotenv_path=env_path, override=False)

    token = (os.getenv("BOT_TOKEN") or "").strip()
    admin_ids = parse_id_list(os.getenv("ADMIN_IDS", ""))
    group_ids = parse_id_list(os.getenv("GROUP_IDS", ""))

    return env_path, token, admin_ids, group_ids


def is_admin(user_id: int | None, admin_ids: list[int]) -> bool:
    """Return True when the sender is an authorized admin."""
    return user_id is not None and user_id in admin_ids


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Simple health check. Replies only to admins."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    await message.reply_text("UniPulse is online.")


async def handle_private_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Broadcast a private admin message to all configured groups."""
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not chat or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    group_ids: list[int] = context.bot_data.get("group_ids", [])

    # Only admins can use the bot. Ignore everyone else.
    if not is_admin(user.id, admin_ids):
        return

    if not group_ids:
        await message.reply_text("No target groups are configured.")
        return

    # Copy the admin's message to each configured group.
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

    await message.reply_text("\n".join(report_lines))


async def ignore_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ignore non-command messages in groups/channels."""
    return


async def on_startup(app: Application) -> None:
    """Run once after the bot connects."""
    me = await app.bot.get_me()
    admin_ids: list[int] = app.bot_data.get("admin_ids", [])
    group_ids: list[int] = app.bot_data.get("group_ids", [])

    logger.info("Connected to Telegram as @%s", me.username)
    logger.info("Configured admins: %d", len(admin_ids))
    logger.info("Configured target groups: %d", len(group_ids))

    if not admin_ids:
        logger.warning("ADMIN_IDS is empty. Bot will ignore all private messages.")
    if not group_ids:
        logger.warning("GROUP_IDS is empty. Broadcasts cannot be delivered.")


def main() -> None:
    """Start the bot."""
    env_path, token, admin_ids, group_ids = load_config()

    if not token:
        raise RuntimeError(
            "BOT_TOKEN is missing. Add it to your environment or .env file.\n"
            f"Expected .env at: {env_path}"
        )

    app: Application = ApplicationBuilder().token(token).post_init(on_startup).build()

    # Store config in bot_data so handlers can access it.
    app.bot_data["admin_ids"] = admin_ids
    app.bot_data["group_ids"] = group_ids
    app.bot_data["env_path"] = str(env_path)

    # Only /start is available (admin-only response).
    app.add_handler(CommandHandler("start", start))

    # Private non-command messages from admins are treated as announcements to broadcast.
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_private_message)
    )

    # Ignore normal group/channel messages.
    app.add_handler(
        MessageHandler((filters.ChatType.GROUPS | filters.ChatType.CHANNEL) & ~filters.COMMAND, ignore_message)
    )

    print("UniPulse is starting... Press Ctrl+C to stop.")
    print(f"Loaded config from: {env_path}")
    print(f"Admins configured: {len(admin_ids)}")
    print(f"Target groups configured: {len(group_ids)}")

    # Run only ONE instance with the same token.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
