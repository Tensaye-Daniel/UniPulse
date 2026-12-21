"""
UniPulse - Telegram announcement management bot.

Behavior:
- Only configured admins can send private messages to the bot.
- When an admin sends a message, the bot copies it to all configured groups.
- Non-admin messages are ignored.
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


def load_config() -> tuple[Path, str, list[int], list[int], Path]:
    """Load bot configuration from environment / .env."""
    env_path = Path(__file__).resolve().parent / ".env"
    # override=False lets Railway/host environment variables take precedence.
    load_dotenv(dotenv_path=env_path, override=False)

    token = (os.getenv("BOT_TOKEN") or "").strip()
    admin_ids = parse_id_list(os.getenv("ADMIN_IDS", ""))
    group_ids = parse_id_list(os.getenv("GROUP_IDS", ""))

    data_path_raw = (os.getenv("DATA_FILE") or "").strip()
    data_path = Path(data_path_raw).expanduser() if data_path_raw else Path(__file__).resolve().parent / "broadcast_map.json"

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
        logger.warning("Broadcast skipped: GROUP_IDS is empty.")
        return

    # Copy the admin's message to each configured group and record message IDs.
    sent_records: list[dict[str, int]] = []
    for group_id in group_ids:
        try:
            sent = await context.bot.copy_message(
                chat_id=group_id,
                from_chat_id=chat.id,
                message_id=message.message_id,
            )
            sent_records.append({"chat_id": group_id, "message_id": sent.message_id})
        except TelegramError as exc:
            logger.warning("Failed to send announcement to %s: %s", group_id, exc)
        except Exception:
            logger.exception("Unexpected error while sending to %s", group_id)

    # Persist mapping so we can delete broadcasts later.
    if sent_records:
        data_path: Path = context.bot_data["data_path"]
        mapping: dict[str, list[dict[str, int]]] = context.bot_data.setdefault("broadcast_map", {})
        key = make_map_key(chat.id, message.message_id)
        mapping[key] = sent_records
        # Keep the map from growing forever (last 500 broadcasts).
        if len(mapping) > 500:
            for old_key in list(mapping.keys())[:-500]:
                mapping.pop(old_key, None)
        save_broadcast_map(data_path, mapping)
        context.bot_data["last_broadcast_key"] = key

    logger.info(
        "Broadcast complete: %s/%s groups received the announcement.",
        len(sent_records),
        len(group_ids),
    )


async def delete_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Delete a broadcast from all groups.

    Usage (admin private chat):
    - Reply with /delete to the original announcement message you sent to the bot -> deletes that broadcast.
    - Send /delete (not a reply) -> deletes the most recent broadcast.
    """
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not chat or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    mapping: dict[str, list[dict[str, int]]] = context.bot_data.setdefault("broadcast_map", {})
    key = None

    # If admin replies to a specific message, delete that message's broadcasts.
    reply = message.reply_to_message
    if reply is not None:
        key = make_map_key(chat.id, reply.message_id)
        if key not in mapping:
            await message.reply_text("No broadcast record found for that message.")
            return
    else:
        key = context.bot_data.get("last_broadcast_key")
        if not key or key not in mapping:
            await message.reply_text("No recent broadcast to delete.")
            return

    records = mapping.get(key, [])
    deleted = 0
    failed = 0
    for rec in records:
        try:
            await context.bot.delete_message(chat_id=rec["chat_id"], message_id=rec["message_id"])
            deleted += 1
        except TelegramError as exc:
            failed += 1
            logger.warning("Failed to delete broadcast message in %s: %s", rec["chat_id"], exc)
        except Exception:
            failed += 1
            logger.exception("Unexpected error while deleting in %s", rec["chat_id"])

    # Remove mapping entry after attempting deletion.
    mapping.pop(key, None)
    if context.bot_data.get("last_broadcast_key") == key:
        # pick a new "last" if any remain
        context.bot_data["last_broadcast_key"] = next(reversed(mapping), None)
    save_broadcast_map(context.bot_data["data_path"], mapping)

    await message.reply_text(f"Deleted {deleted}/{len(records)} group messages." + (f" Failed: {failed}." if failed else ""))


async def ignore_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ignore non-command messages in groups/channels."""
    return


async def on_startup(app: Application) -> None:
    """Run once after the bot connects."""
    me = await app.bot.get_me()
    admin_ids: list[int] = app.bot_data.get("admin_ids", [])
    group_ids: list[int] = app.bot_data.get("group_ids", [])
    data_path: Path = app.bot_data["data_path"]
    app.bot_data["broadcast_map"] = load_broadcast_map(data_path)
    # Set last key to the most recently inserted one (dict preserves insertion order).
    app.bot_data["last_broadcast_key"] = next(reversed(app.bot_data["broadcast_map"]), None)

    logger.info("Connected to Telegram as @%s", me.username)
    logger.info("Configured admins: %d", len(admin_ids))
    logger.info("Configured target groups: %d", len(group_ids))
    logger.info("Broadcast map entries: %d (%s)", len(app.bot_data["broadcast_map"]), data_path)

    if not admin_ids:
        logger.warning("ADMIN_IDS is empty. Bot will ignore all private messages.")
    if not group_ids:
        logger.warning("GROUP_IDS is empty. Broadcasts cannot be delivered.")


def main() -> None:
    """Start the bot."""
    env_path, token, admin_ids, group_ids, data_path = load_config()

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
    app.bot_data["data_path"] = data_path
    app.bot_data["broadcast_map"] = {}

    # Admin-only commands in private chat.
    app.add_handler(CommandHandler("start", start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("delete", delete_broadcast, filters=filters.ChatType.PRIVATE))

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
    print(f"Data file: {data_path}")

    # Run only ONE instance with the same token.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
