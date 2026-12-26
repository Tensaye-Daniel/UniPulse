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

<b>Send an announcement to all groups</b>
• Send (or forward) any message to me in this private chat.
• I will copy it to all configured groups and tell you the result.

<b>Send to specific group(s)</b>
• Use <code>/groups</code> to see group numbers.
• <b>Reply</b> to a message with <code>/send 1</code> or <code>/send 1,3</code> to send it to selected groups.
• Or send <code>/send 2 Your message here</code> to send a text message to group 2.
• Use <code>/send all ...</code> (or reply with <code>/send all</code>) to send to all groups.

<b>Delete an announcement</b>
• <b>Delete a specific one:</b> reply to the original message you sent me with <code>/delete</code>
• <b>Delete the latest one:</b> send <code>/delete</code> with no reply

<b>Commands</b>
• /start - show this help
• /help - show this help
• /groups - list target groups with numbers
• /status - show bot status and configured groups
• /id - show your Telegram ID
• /send - send to specific group(s)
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


def parse_target_groups(raw_value: str, group_ids: list[int]) -> tuple[list[int], list[str]]:
    """Parse a selector like 'all', '1', '1,3', or a group ID into configured group IDs."""
    raw = (raw_value or "").strip().lower()
    if not raw:
        return [], ["Missing target. Use /groups to see numbers, then /send 1 ... or /send all ..."]

    if raw in {"all", "*"}:
        return list(group_ids), []

    tokens = [t.strip() for t in raw.replace(";", ",").replace(" ", ",").split(",") if t.strip()]
    if not tokens:
        return [], ["Missing target group number."]

    selected: list[int] = []
    errors: list[str] = []
    seen: set[int] = set()
    for token in tokens:
        if token.lstrip("-").isdigit():
            value = int(token)
            if value in group_ids:
                group_id = value
            elif value > 0 and value <= len(group_ids):
                group_id = group_ids[value - 1]
            elif token.startswith("-"):
                errors.append(f"Group ID {value} is not in GROUP_IDS. Use /groups to see valid targets.")
                continue
            else:
                errors.append(f"Group {value} is not in the configured list (1-{len(group_ids)}).")
                continue
        else:
            errors.append(f"Invalid group selector: {token!r}")
            continue
        if group_id not in seen:
            seen.add(group_id)
            selected.append(group_id)

    return selected, errors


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
    """Return a human-friendly label for a chat without exposing IDs."""
    try:
        chat = await bot.get_chat(chat_id)
        name = chat.title or chat.full_name or (f"@{chat.username}" if chat.username else None)
        if name:
            if chat.username and chat.title:
                return f"{name} (@{chat.username})"
            return name
        return "Unknown group"
    except Exception:
        return "Unknown group"


def format_group_result(label: str, ok: bool, error: str | None = None) -> str:
    if ok:
        return f"✅ {label}"
    if error:
        return f"❌ {label} — {error}"
    return f"❌ {label}"


def record_broadcast(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    source_chat_id: int,
    source_message_id: int,
    sent_records: list[dict[str, int]],
) -> None:
    """Save a broadcast mapping for /delete and update last broadcast pointer."""
    if not sent_records:
        return
    data_path: Path = context.bot_data["data_path"]
    mapping: dict[str, list[dict[str, int]]] = context.bot_data.setdefault("broadcast_map", {})
    key = make_map_key(source_chat_id, source_message_id)
    mapping[key] = sent_records
    # Keep the map from growing forever (last 500 broadcasts).
    if len(mapping) > 500:
        for old_key in list(mapping.keys())[:-500]:
            mapping.pop(old_key, None)
    save_broadcast_map(data_path, mapping)
    context.bot_data["last_broadcast_key"] = key


async def send_copy_to_groups(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    from_chat_id: int,
    message_id: int,
    target_group_ids: list[int],
) -> tuple[list[dict[str, int]], list[str]]:
    """Copy a message to target groups and return (sent_records, result_lines)."""
    sent_records: list[dict[str, int]] = []
    result_lines: list[str] = []
    for group_id in target_group_ids:
        label = await resolve_chat_label(context.bot, group_id)
        try:
            sent = await context.bot.copy_message(
                chat_id=group_id,
                from_chat_id=from_chat_id,
                message_id=message_id,
            )
            sent_records.append({"chat_id": group_id, "message_id": sent.message_id})
            result_lines.append(format_group_result(label, True))
        except TelegramError as exc:
            logger.warning("Failed to send announcement to %s: %s", group_id, exc)
            result_lines.append(format_group_result(label, False, str(exc)))
        except Exception as exc:
            logger.exception("Unexpected error while sending to %s", group_id)
            result_lines.append(format_group_result(label, False, str(exc)))
    return sent_records, result_lines


async def send_text_to_groups(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    text: str,
    target_group_ids: list[int],
) -> tuple[list[dict[str, int]], list[str]]:
    """Send a text message to target groups and return (sent_records, result_lines)."""
    sent_records: list[dict[str, int]] = []
    result_lines: list[str] = []
    for group_id in target_group_ids:
        label = await resolve_chat_label(context.bot, group_id)
        try:
            sent = await context.bot.send_message(chat_id=group_id, text=text)
            sent_records.append({"chat_id": group_id, "message_id": sent.message_id})
            result_lines.append(format_group_result(label, True))
        except TelegramError as exc:
            logger.warning("Failed to send text announcement to %s: %s", group_id, exc)
            result_lines.append(format_group_result(label, False, str(exc)))
        except Exception as exc:
            logger.exception("Unexpected error while sending text to %s", group_id)
            result_lines.append(format_group_result(label, False, str(exc)))
    return sent_records, result_lines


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


async def groups_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """List configured target groups with numbers for /send."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    group_ids: list[int] = context.bot_data.get("group_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    if not group_ids:
        await message.reply_text("⚠️ No target groups are configured. Set GROUP_IDS in your environment.")
        return

    lines = ["<b>Target groups</b>", "Use these numbers with <code>/send</code> (e.g. <code>/send 1</code> or <code>/send 1,3</code>).", ""]
    for idx, group_id in enumerate(group_ids, start=1):
        label = await resolve_chat_label(context.bot, group_id)
        lines.append(f"{idx}. {label}")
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
        for idx, group_id in enumerate(group_ids, start=1):
            label = await resolve_chat_label(context.bot, group_id)
            lines.append(f"• {idx}. {label}")

    if not admin_ids:
        lines.append("")
        lines.append("⚠️ ADMIN_IDS is empty. Add your Telegram ID to the environment config.")
    if not group_ids:
        lines.append("")
        lines.append("⚠️ GROUP_IDS is empty. Add target group IDs to the environment config.")

    await message.reply_text("\n".join(lines), parse_mode="HTML")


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
        await message.reply_text(
            "⚠️ No target groups are configured.\n"
        )
        return

    # Let the admin know work has started (useful when there are several groups).
    progress = await message.reply_text(f"Sending to {len(group_ids)} group(s)...")

    # Copy the admin's message to each configured group and record message IDs.
    sent_records, result_lines = await send_copy_to_groups(
        context,
        from_chat_id=chat.id,
        message_id=message.message_id,
        target_group_ids=group_ids,
    )

    # Persist mapping so we can delete broadcasts later.
    record_broadcast(
        context,
        source_chat_id=chat.id,
        source_message_id=message.message_id,
        sent_records=sent_records,
    )

    success_count = len(sent_records)
    total = len(group_ids)
    failed = total - success_count

    summary = f"📣 Broadcast finished: {success_count}/{total} delivered."
    if failed:
        summary += f" {failed} failed."
    summary += "\n\n" + "\n".join(result_lines)
    if success_count:
        summary += (
            "\n\nTo remove this broadcast from groups: reply to your original message with /delete."
        )

    try:
        await progress.edit_text(summary)
    except Exception:
        await message.reply_text(summary)

    logger.info("Broadcast complete: %s/%s groups received the announcement.", success_count, total)


async def send_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a message to selected groups.

    Usage (admin private chat):
    - Reply to a message with /send 1 or /send 1,3 (copies that message).
    - Or /send 2 Your text here (sends the text as a new message).
    - /send all ... selects all configured groups.
    """
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not chat or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    group_ids: list[int] = context.bot_data.get("group_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    if not group_ids:
        await message.reply_text("⚠️ No target groups are configured. Set GROUP_IDS in your environment.")
        return

    raw_args = (context.args or [])
    selector = raw_args[0] if raw_args else ""
    selected_ids, errors = parse_target_groups(selector, group_ids)
    if errors or not selected_ids:
        await message.reply_text(
            "❌ " + " ".join(errors) + "\n\nUse /groups to see numbers, then /send 1,3 or /send 2 Your message."
        )
        return

    reply = message.reply_to_message
    text = " ".join(raw_args[1:]).strip()

    if reply is not None:
        source_chat_id = reply.chat_id
        source_message_id = reply.message_id
        progress = await message.reply_text(f"Sending to {len(selected_ids)} selected group(s)...")
        sent_records, result_lines = await send_copy_to_groups(
            context,
            from_chat_id=source_chat_id,
            message_id=source_message_id,
            target_group_ids=selected_ids,
        )
    elif text:
        source_chat_id = chat.id
        source_message_id = message.message_id
        progress = await message.reply_text(f"Sending to {len(selected_ids)} selected group(s)...")
        sent_records, result_lines = await send_text_to_groups(
            context,
            text=text,
            target_group_ids=selected_ids,
        )
    else:
        await message.reply_text(
            "Reply to a message with <code>/send 1</code> to copy it, "
            "or write text after the group number: <code>/send 2 Your message</code>.\n"
            "Use /groups to see group numbers.",
            parse_mode="HTML",
        )
        return

    record_broadcast(
        context,
        source_chat_id=source_chat_id,
        source_message_id=source_message_id,
        sent_records=sent_records,
    )

    success_count = len(sent_records)
    total = len(selected_ids)
    failed = total - success_count
    summary = f"📣 Send finished: {success_count}/{total} delivered."
    if failed:
        summary += f" {failed} failed."
    summary += "\n\n" + "\n".join(result_lines)
    if success_count:
        summary += "\n\nTo remove this from groups: reply to the original message with /delete."

    try:
        await progress.edit_text(summary)
    except Exception:
        await message.reply_text(summary)

    logger.info("Selective send complete: %s/%s groups received the announcement.", success_count, total)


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
            await message.reply_text(
                "I don't have a saved broadcast record for that message.\n\n"
                "Tips:\n"
                "• Reply with /delete to the original message you sent me (not a forwarded copy).\n"
                "• I can only delete broadcasts I sent and still have saved.\n"
                "• If the bot was restarted on a temporary filesystem, older records may be gone."
            )
            return
    else:
        key = context.bot_data.get("last_broadcast_key")
        if not key or key not in mapping:
            await message.reply_text(
                "No recent broadcast to delete.\n\n"
            )
            return

    records = mapping.get(key, [])
    progress = await message.reply_text(f"🗑 Deleting broadcast from {len(records)} group(s)...")

    deleted = 0
    result_lines: list[str] = []
    for rec in records:
        label = await resolve_chat_label(context.bot, rec["chat_id"])
        try:
            await context.bot.delete_message(chat_id=rec["chat_id"], message_id=rec["message_id"])
            deleted += 1
            result_lines.append(format_group_result(label, True))
        except TelegramError as exc:
            logger.warning("Failed to delete broadcast message in %s: %s", rec["chat_id"], exc)
            result_lines.append(format_group_result(label, False, str(exc)))
        except Exception as exc:
            logger.exception("Unexpected error while deleting in %s", rec["chat_id"])
            result_lines.append(format_group_result(label, False, str(exc)))

    # Remove mapping entry after attempting deletion.
    mapping.pop(key, None)
    if context.bot_data.get("last_broadcast_key") == key:
        # pick a new "last" if any remain
        context.bot_data["last_broadcast_key"] = next(reversed(mapping), None)
    save_broadcast_map(context.bot_data["data_path"], mapping)

    failed = len(records) - deleted
    summary = f"🗑 Delete finished: {deleted}/{len(records)} deleted."
    if failed:
        summary += f" {failed} failed."
    summary += "\n\n" + "\n".join(result_lines)

    try:
        await progress.edit_text(summary)
    except Exception:
        await message.reply_text(summary)


async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Helpful response for unknown commands in private admin chat."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    admin_ids: list[int] = context.bot_data.get("admin_ids", [])
    if not is_admin(user.id, admin_ids):
        return

    await message.reply_text(
        "I don't recognize that command.\n\n"
        "Use /help to see what I can do."
    )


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


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log unexpected errors without crashing the process."""
    logger.exception("Unhandled error while processing update", exc_info=context.error)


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
    app.add_handler(CommandHandler("help", help_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("groups", groups_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("status", status_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("id", id_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("send", send_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("delete", delete_broadcast, filters=filters.ChatType.PRIVATE))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.COMMAND, unknown_command))

    # Private non-command messages from admins are treated as announcements to broadcast.
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_private_message)
    )

    # Ignore normal group/channel messages.
    app.add_handler(
        MessageHandler((filters.ChatType.GROUPS | filters.ChatType.CHANNEL) & ~filters.COMMAND, ignore_message)
    )

    app.add_error_handler(on_error)

    print("UniPulse is starting... Press Ctrl+C to stop.")
    print(f"Loaded config from: {env_path}")
    print(f"Admins configured: {len(admin_ids)}")
    print(f"Target groups configured: {len(group_ids)}")
    print(f"Data file: {data_path}")

    # Run only ONE instance with the same token.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
