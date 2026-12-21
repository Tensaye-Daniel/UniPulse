"""
UniPulse - Telegram announcement management bot.

Behavior:
- Only configured admins can use the bot in private chat.
- When an admin sends a message to the bot, UniPulse copies it to all configured groups.
- The bot reports delivery results so admins know what happened.
- /delete removes a broadcast from all groups.
"""

from __future__ import annotations

import json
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

HELP_TEXT = """\
<b>UniPulse - Admin Guide</b>

<b>Send an announcement</b>
• Send (or forward) any message to me in this private chat.
• I will copy it to all configured groups and tell you the result.

<b>Delete an announcement</b>
• <b>Delete a specific one:</b> reply to the original message you sent me with <code>/delete</code>
• <b>Delete the latest one:</b> send <code>/delete</code> with no reply

<b>Commands</b>
• /start - show this help
• /help - show this help
• /status - show bot status and configured groups
• /id - show your Telegram ID
• /delete - delete a broadcast (see above)

<b>Tips</b>
• Only configured admins can use this bot.
• If a message fails to send or delete, I will show which group failed.
• The bot must be in each target group and have permission to post and delete messages.
"""


def parse_id_list(raw_value: str) -> list[int]:
    """Parse comma/semicolon/space-separated IDs into a list of integers."""
    ids: list[int] = []
    for part in raw_value.replace(";", ",").replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        # Allow space-separated values inside a chunk too.
        for token in part.split():
            token = token.strip()
            if not token:
                continue
            try:
                ids.append(int(token))
            except ValueError:
                logger.warning("Skipping invalid ID value in config: %r", token)
    # Preserve order but remove duplicates.
    seen: set[int] = set()
    unique: list[int] = []
    for value in ids:
        if value not in seen:
            seen.add(value)
            unique.append(value)
    return unique


def load_config() -> tuple[Path, str, list[int], list[int], Path]:
    """Load bot configuration from environment / .env."""
    env_path = Path(__file__).resolve().parent / ".env"
    # override=False lets Railway/host environment variables take precedence.
    load_dotenv(dotenv_path=env_path, override=False)

    token = (os.getenv("BOT_TOKEN") or "").strip()
    admin_ids = parse_id_list(os.getenv("ADMIN_IDS", ""))
    group_ids = parse_id_list(os.getenv("GROUP_IDS", ""))

    data_path_raw = (os.getenv("DATA_FILE") or "").strip()
    data_path = (
        Path(data_path_raw).expanduser()
        if data_path_raw
        else Path(__file__).resolve().parent / "broadcast_map.json"
    )

    return env_path, token, admin_ids, group_ids, data_path


def is_admin(user_id: int | None, admin_ids: list[int]) -> bool:
    """Return True when the sender is an authorized admin."""
    return user_id is not None and user_id in admin_ids


def load_broadcast_map(data_path: Path) -> dict[str, list[dict[str, int]]]:
    """Load mapping of admin messages to broadcasted group messages."""
    if not data_path.exists():
        return {}
    try:
        data = json.loads(data_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            # Ensure expected shape.
            cleaned: dict[str, list[dict[str, int]]] = {}
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, list):
                    items: list[dict[str, int]] = []
                    for item in v:
                        if (
                            isinstance(item, dict)
                            and isinstance(item.get("chat_id"), int)
                            and isinstance(item.get("message_id"), int)
                        ):
                            items.append({"chat_id": item["chat_id"], "message_id": item["message_id"]})
                    if items:
                        cleaned[k] = items
            return cleaned
    except Exception:
        logger.warning("Could not read broadcast map from %s. Starting fresh.", data_path)
    return {}


def save_broadcast_map(data_path: Path, mapping: dict[str, list[dict[str, int]]]) -> None:
    """Persist broadcast mapping to disk."""
    data_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = data_path.with_suffix(data_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(data_path)


def make_map_key(chat_id: int, message_id: int) -> str:
    return f"{chat_id}:{message_id}"


async def resolve_chat_label(bot, chat_id: int) -> str:
    """Return a human-friendly label for a chat ID."""
    try:
        chat = await bot.get_chat(chat_id)
        name = chat.title or chat.full_name or chat.username or str(chat_id)
        if chat.username and chat.title:
            return f"{name} (@{chat.username}, {chat_id})"
        return f"{name} ({chat_id})"
    except Exception:
        return str(chat_id)


def format_group_result(label: str, ok: bool, error: str | None = None) -> str:
    if ok:
        return f"✅ {label}"
    if error:
        return f"❌ {label} — {error}"
    return f"❌ {label}"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show a friendly help message. Replies only to admins."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    await message.reply_text(HELP_TEXT, parse_mode="HTML")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Alias for /start."""
    await start(update, context)


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the sender's Telegram ID (admin-only)."""
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    lines = [f"Your Telegram user ID: <code>{user.id}</code>"]
    if chat.type != "private":
        lines.append(f"This chat ID: <code>{chat.id}</code>")
    await message.reply_text("\n".join(lines), parse_mode="HTML")


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show configuration and health info (admin-only)."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    group_ids: list[int] = context.bot_data.get("group_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    mapping: dict[str, list[dict[str, int]]] = context.bot_data.get("broadcast_map", {})
    last_key = context.bot_data.get("last_broadcast_key")
    last_status = "available" if last_key and last_key in mapping else "none"

    lines: list[str] = [
        "<b>UniPulse status</b>",
        f"• Admins configured: <b>{len(admin_ids)}</b>",
        f"• Target groups configured: <b>{len(group_ids)}</b>",
        f"• Saved broadcasts (for delete): <b>{len(mapping)}</b>",
        f"• Last broadcast: <b>{last_status}</b>",
        "",
        "<b>Target groups</b>",
    ]

    if not group_ids:
        lines.append("• (none configured)")
    else:
        for group_id in group_ids:
            label = await resolve_chat_label(context.bot, group_id)
            lines.append(f"• {label}")

    if not admin_ids:
        lines.append("")
        lines.append("⚠️ ADMIN_IDS is empty. Add your Telegram ID to the environment config.")
    if not group_ids:
        lines.append("")
        lines.append("⚠️ GROUP_IDS is empty. Add target group IDs to the environment config.")

    await message.reply_text("\n".join(lines), parse_mode="HTML")
