"""Task 2: forward one Anime File Channel upload to Rename Bot and answer its prompt.

No media download, file editing, document-button selection, output monitoring,
or publishing is performed by this module.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from helper.task2_filename import render_task2_filename

logger = logging.getLogger(__name__)
SETTINGS_COLLECTION = "anime_autopost_settings"
STATE_COLLECTION = "anime_autopost_task2_state"
STATE_ID = "primary"

_PROMPT_HEADER_RE = re.compile(r"(?is)Please\s+Enter\s+New\s+Filename\s*\.{3}")
_OLD_NAME_RE = re.compile(r"(?im)^\s*Old\s+File\s+Name\s*:-\s*(.+?)\s*$")


def extract_old_filename_prompt(text: str) -> Optional[str]:
    """Return the old filename only for the exact Rename Bot prompt shape."""
    content = str(text or "")
    if not _PROMPT_HEADER_RE.search(content):
        return None
    match = _OLD_NAME_RE.search(content)
    if not match:
        return None
    filename = match.group(1).strip().strip("`\"'")
    return Path(filename.replace("\\", "/")).name if filename else None


def _database():
    from helper.database import codeflixbots

    return codeflixbots.codeflixbots


def _settings():
    return _database()[SETTINGS_COLLECTION]


def _state():
    return _database()[STATE_COLLECTION]


def _media_filename(message) -> Optional[str]:
    for attribute in ("document", "video", "audio", "animation"):
        media = getattr(message, attribute, None)
        if media:
            value = getattr(media, "file_name", None)
            if value:
                return Path(str(value).replace("\\", "/")).name
            # Keep a useful marker for media without an exposed filename; the
            # Rename Bot prompt remains the authoritative original filename.
            unique_id = getattr(media, "file_unique_id", None)
            return f"telegram_file_{unique_id}" if unique_id else None
    return None


def _same_filename(left: str, right: str) -> bool:
    return Path(str(left).replace("\\", "/")).name.casefold() == Path(
        str(right).replace("\\", "/")
    ).name.casefold()


async def _task3_owns_workflow() -> bool:
    """Avoid sending the same source or Rename Bot prompt through Task 2."""
    try:
        from helper.personal_task3 import has_active_task

        return await has_active_task()
    except Exception:
        logger.exception("Could not inspect Task 3 state before Task 2 handling")
        return False


async def handle_anime_file(client, message) -> None:
    """Forward exactly one new file message if Task 2 is currently idle."""
    try:
        settings = await _settings().find_one({"_id": "primary"})
        if not settings:
            return
        source_chat_id = settings.get("anime_file_channel_id")
        rename_bot_id = settings.get("rename_bot_id")
        if not source_chat_id or not rename_bot_id:
            return
        if int(getattr(message.chat, "id", 0)) != int(source_chat_id):
            return

        if await _task3_owns_workflow():
            logger.info("Task 2 stood aside because Task 3 owns the configured Anime File Channel workflow")
            return

        source_filename = _media_filename(message)
        if not source_filename:
            return

        state = _state()
        await state.update_one(
            {"_id": STATE_ID},
            {"$setOnInsert": {"active": False, "phase": "idle"}},
            upsert=True,
        )
        claim = await state.update_one(
            {
                "_id": STATE_ID,
                "active": False,
                "last_source_message_id": {"$ne": int(message.id)},
            },
            {
                "$set": {
                    "active": True,
                    "phase": "awaiting_prompt",
                    "source_chat_id": int(source_chat_id),
                    "source_message_id": int(message.id),
                    "source_filename": source_filename,
                    "rename_bot_id": int(rename_bot_id),
                    "started_at": datetime.now(timezone.utc),
                    "last_source_message_id": int(message.id),
                }
            },
        )
        if getattr(claim, "modified_count", 0) != 1:
            logger.info(
                "Task 2 ignored channel file message %s because another file is active or it was already handled",
                getattr(message, "id", "unknown"),
            )
            return

        try:
            await client.forward_messages(
                chat_id=int(rename_bot_id),
                from_chat_id=int(source_chat_id),
                message_ids=int(message.id),
            )
            logger.info(
                "Task 2 forwarded one file from channel %s (message %s) to Rename Bot %s",
                source_chat_id, message.id, rename_bot_id,
            )
        except Exception as exc:
            await state.update_one(
                {"_id": STATE_ID, "source_message_id": int(message.id)},
                {"$set": {
                    "active": False,
                    "phase": "forward_failed",
                    "last_error": type(exc).__name__,
                    "updated_at": datetime.now(timezone.utc),
                }},
            )
            logger.exception("Task 2 could not forward channel message %s", message.id)
    except Exception:
        logger.exception("Task 2 channel-file handler failed")


async def handle_rename_prompt(client, message) -> None:
    """Reply only to the configured Rename Bot's exact filename prompt."""
    try:
        settings = await _settings().find_one({"_id": "primary"})
        if not settings:
            return
        rename_bot_id = settings.get("rename_bot_id")
        if not rename_bot_id:
            return
        chat_id = int(getattr(message.chat, "id", 0))
        sender = getattr(message, "from_user", None)
        sender_id = getattr(sender, "id", None)
        if chat_id != int(rename_bot_id) or sender_id != int(rename_bot_id):
            return

        if await _task3_owns_workflow():
            logger.info("Task 2 stood aside because Task 3 owns the active Rename Bot prompt")
            return

        prompt_text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
        original_filename = extract_old_filename_prompt(prompt_text)
        if not original_filename:
            return

        state = _state()
        current = await state.find_one({"_id": STATE_ID})
        if not current or not current.get("active") or current.get("phase") != "awaiting_prompt":
            logger.info("Task 2 ignored a Rename Bot prompt because no file is awaiting a filename")
            return

        expected_filename = current.get("source_filename")
        if expected_filename and not str(expected_filename).startswith("telegram_file_"):
            if not _same_filename(expected_filename, original_filename):
                logger.warning(
                    "Task 2 ignored Rename Bot prompt: old filename did not match the active channel file"
                )
                return

        template = settings.get("rename_format")
        if not template:
            logger.error("Task 2 has no saved rename format; set it with /setrenameformat")
            return
        new_filename = render_task2_filename(original_filename, template)
        if not new_filename:
            logger.error("Task 2 rendered an empty filename; no reply was sent")
            return

        claim = await state.update_one(
            {
                "_id": STATE_ID,
                "active": True,
                "phase": "awaiting_prompt",
                "source_message_id": current.get("source_message_id"),
            },
            {"$set": {
                "phase": "responding",
                "prompt_message_id": int(message.id),
                "generated_filename": new_filename,
                "updated_at": datetime.now(timezone.utc),
            }},
        )
        if getattr(claim, "modified_count", 0) != 1:
            return

        try:
            # This is deliberately only the filename, sent as a direct reply to
            # the Rename Bot's prompt. No button selection or further workflow.
            await message.reply_text(new_filename, quote=True, parse_mode=None)
        except Exception:
            await state.update_one(
                {"_id": STATE_ID, "prompt_message_id": int(message.id)},
                {"$set": {"phase": "awaiting_prompt"}},
            )
            logger.exception("Task 2 could not reply to Rename Bot prompt %s", message.id)
            return

        await state.update_one(
            {"_id": STATE_ID, "prompt_message_id": int(message.id)},
            {"$set": {
                "active": False,
                "phase": "idle",
                "completed_at": datetime.now(timezone.utc),
            }},
        )
        logger.info("Task 2 replied with the generated filename to Rename Bot prompt %s", message.id)
    except Exception:
        logger.exception("Task 2 Rename Bot prompt handler failed")


def install_personal_account_handlers(client) -> bool:
    """Attach Task 2 handlers once to the logged-in personal Telegram client."""
    if getattr(client, "_aniflix_task2_handlers_installed", False):
        return False
    from pyrogram import filters
    from pyrogram.handlers import MessageHandler

    client.add_handler(MessageHandler(handle_anime_file, filters.channel), group=50)
    client.add_handler(MessageHandler(handle_rename_prompt, filters.private), group=50)
    client._aniflix_task2_handlers_installed = True
    logger.info("Task 2 personal-account handlers installed")
    return True
