
"""
Task 2: Forward multiple Anime File Channel uploads to Rename Bot
immediately, rename each file independently, select Document, send
/getlinkauto once per batch, and forward completed outputs.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from helper.task2_filename import parse_task2_filename, render_task2_filename

logger = logging.getLogger(__name__)

SETTINGS_COLLECTION = "anime_autopost_settings"
STATE_COLLECTION = "anime_autopost_task2_state"
STATE_ID = "primary"

_QUEUE_LOCK = asyncio.Lock()

_PROMPT_HEADER_RE = re.compile(
    r"(?is)Please\s+Enter\s+New\s+Filename\s*\.{3}"
)
_OLD_NAME_RE = re.compile(
    r"(?im)^\s*Old\s+File\s+Name\s*:-\s*(.+?)\s*$"
)
_SELECT_OUTPUT_TYPE_RE = re.compile(
    r"(?i)\bSelect\s+The\s+Output\s+File\s+Type\b"
)
_DOCUMENT_LABEL_RE = re.compile(
    r"(?i)(?:^|[\s\[\(\|•\-–—:]+)(?:doc|document)(?:[\s\]\)\|•\-–—:]+|$)"
)
_VIDEO_LABEL_RE = re.compile(
    r"(?i)(?:^|[\s\[\(\|•\-–—:]+)(?:vid|video)(?:[\s\]\)\|•\-–—:]+|$)"
)
_RES_P_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{2,4}[pP])(?![A-Za-z0-9])"
)


def extract_old_filename_prompt(text: str) -> Optional[str]:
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


def _text_of(message) -> str:
    return str(
        getattr(message, "text", None)
        or getattr(message, "caption", None)
        or ""
    )


def _media_filename(message) -> Optional[str]:
    for attribute in ("document", "video", "audio", "animation"):
        media = getattr(message, attribute, None)

        if media:
            value = getattr(media, "file_name", None)

            if value:
                return Path(str(value).replace("\\", "/")).name

            unique_id = getattr(media, "file_unique_id", None)

            return f"telegram_file_{unique_id}" if unique_id else None

    return None


def _same_filename(left: str, right: str) -> bool:
    return (
        Path(str(left).replace("\\", "/")).name.casefold()
        ==
        Path(str(right).replace("\\", "/")).name.casefold()
    )


def _detect_quality(filename: str, caption: str = "") -> str:
    parsed = parse_task2_filename(filename or "")

    quality = str(parsed.get("quality") or "").strip()

    if quality and quality.casefold() != "unknown":
        return quality

    for source in (filename or "", caption or ""):
        match = _RES_P_RE.search(source)

        if match:
            return match.group(1)

    return ""


def _render_filename_with_fallback(
    original_filename: str,
    template: str,
    caption: str = "",
) -> str:

    rendered = render_task2_filename(original_filename, template)

    if not rendered:
        return ""

    quality = _detect_quality(original_filename, caption)

    if quality:

        rendered = re.sub(
            r"(?i)\[\s*unknown\s*\]",
            f"[{quality}]",
            rendered,
        )

        if "unknown" in str(
            parse_task2_filename(original_filename).get("quality", "")
        ).casefold():

            rendered = re.sub(
                r"(?i)(?<![A-Za-z0-9])unknown(?![A-Za-z0-9])",
                quality,
                rendered,
            )

    return rendered


async def _task3_owns_workflow() -> bool:
    try:
        from helper.personal_task3 import has_active_task

        return await has_active_task()

    except Exception:
        logger.exception(
            "Could not inspect Task 3 state before Task 2 handling"
        )

        return False


async def _get_state() -> Optional[dict[str, Any]]:
    return await _state().find_one({"_id": STATE_ID})


async def _save_state(doc: dict[str, Any]) -> None:
    payload = dict(doc)

    payload.pop("_id", None)

    payload["updated_at"] = datetime.now(timezone.utc)

    await _state().update_one(
        {"_id": STATE_ID},
        {"$set": payload},
        upsert=True,
    )


def _unfinished_files(state: dict) -> list:
    return [
        item for item in (state.get("files") or [])
        if item.get("phase") not in {"complete", "failed"}
    ]


def _find_prompt_file(files: list, original_filename: str):
    # Match the exact original filename first.
    for item in files:

        if item.get("phase") != "awaiting_prompt":
            continue

        expected = str(item.get("source_filename") or "")

        if (
            expected
            and not expected.startswith("telegram_file_")
            and _same_filename(expected, original_filename)
        ):
            return item

    # Fallback for Telegram files without original filenames.
    for item in files:

        if item.get("phase") == "awaiting_prompt":

            expected = str(item.get("source_filename") or "")

            if expected.startswith("telegram_file_"):
                return item

    return None


def _find_output_file(files: list, output_filename: str):
    # The rename bot can return a document very quickly after the callback.
    # Include selecting_document so an early output update is not lost while
    # the click request is still returning to this client.
    for item in files:

        if item.get("phase") not in {"selecting_document", "waiting_output"}:
            continue

        expected = str(item.get("generated_filename") or "")

        if expected and _same_filename(expected, output_filename):
            return item

    return None


def _reply_to_message_id(message) -> Optional[int]:
    """Return the id of the message this Rename Bot message replies to."""
    reply = getattr(message, "reply_to_message", None)
    reply_id = getattr(reply, "id", None) if reply is not None else None
    if reply_id is None:
        reply_id = getattr(message, "reply_to_message_id", None)
    try:
        return int(reply_id) if reply_id is not None else None
    except (TypeError, ValueError):
        return None


def _find_document_file(files: list, message):
    waiting = [item for item in files if item.get("phase") == "awaiting_document"]
    if not waiting:
        return None

    message_id = int(getattr(message, "id", 0) or 0)
    reply_to_id = _reply_to_message_id(message)
    message_text = _text_of(message).casefold()

    # Prefer an exact association. Some Rename Bots edit the original prompt
    # to add the Document button; others send a new reply to our filename reply.
    for item in waiting:
        prompt_id = item.get("prompt_message_id")
        reply_id = item.get("filename_reply_message_id")
        if message_id and prompt_id is not None and message_id == int(prompt_id):
            return item
        if reply_to_id is not None and reply_to_id in {
            int(value) for value in (prompt_id, reply_id) if value is not None
        }:
            return item

    # Some Rename Bots include the generated filename in their output-type
    # prompt. Use it when available before falling back to arrival order.
    text_matches = [
        item for item in waiting
        if item.get("generated_filename")
        and str(item["generated_filename"]).casefold() in message_text
    ]
    if len(text_matches) == 1:
        return text_matches[0]

    # Legacy Rename Bots send a generic button message without a reply link or
    # filename. Their prompts are FIFO, so preserve the existing queue order.
    return waiting[0]


# ---------------------------------------------------------
# FORWARD EVERY SOURCE FILE IMMEDIATELY
# ---------------------------------------------------------

async def handle_anime_file(client, message) -> None:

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
            logger.info("Task 2 stood aside because Task 3 owns the workflow")
            return

        source_filename = _media_filename(message)

        if not source_filename:
            return

        message_id = int(message.id)

        caption = str(getattr(message, "caption", None) or "")

        # Register this file independently.
        async with _QUEUE_LOCK:

            current = await _get_state()

            if not current:
                current = {
                    "_id": STATE_ID,
                    "active": False,
                    "files": [],
                }

            files = list(current.get("files") or [])

            # Prevent duplicate source messages.
            if any(
                int(item.get("source_message_id", -1)) == message_id
                for item in files
            ):
                return

            # A new batch starts only after the previous batch is complete.
            if not _unfinished_files(current):

                files = []

                current["getlinkauto_attempted"] = False
                current["getlinkauto_sent"] = False

                current.pop("getlinkauto_failed", None)
                current.pop("getlinkauto_error", None)

            file_state = {
                "source_chat_id": int(source_chat_id),
                "rename_bot_id": int(rename_bot_id),
                "source_message_id": message_id,
                "source_filename": source_filename,
                "source_caption": caption,
                "phase": "forwarding",
                "output_forwarded": False,
                "seen_output_message_ids": [],
                "started_at": datetime.now(timezone.utc),
            }

            files.append(file_state)

            current["files"] = files
            current["active"] = True
            current["phase"] = "processing_multiple_files"
            current["last_source_message_id"] = message_id

            await _save_state(current)

        # IMPORTANT:
        # Every incoming file is forwarded immediately.
        # No waiting for another file to finish renaming.

        try:

            await client.forward_messages(
                chat_id=int(rename_bot_id),
                from_chat_id=int(source_chat_id),
                message_ids=message_id,
            )

        except Exception as exc:

            async with _QUEUE_LOCK:

                current = await _get_state()

                if current:

                    for item in current.get("files", []):

                        if int(item.get("source_message_id", -1)) == message_id:

                            item["phase"] = "failed"
                            item["last_error"] = type(exc).__name__

                    current["active"] = bool(_unfinished_files(current))

                    await _save_state(current)

            logger.exception(
                "Task 2 could not forward source file %s",
                source_filename,
            )

            return

        async with _QUEUE_LOCK:

            current = await _get_state()

            if current:

                for item in current.get("files", []):

                    if int(item.get("source_message_id", -1)) == message_id:

                        item["phase"] = "awaiting_prompt"

                await _save_state(current)

        logger.info(
            "Task 2 forwarded file immediately: %s",
            source_filename,
        )

    except Exception:
        logger.exception("Task 2 channel-file handler failed")


# ---------------------------------------------------------
# DOCUMENT BUTTON DETECTION
# ---------------------------------------------------------

def _is_document_button_label(raw_label: str) -> bool:

    label = str(raw_label or "").strip()

    if not label or _VIDEO_LABEL_RE.search(label):
        return False

    return bool(
        _DOCUMENT_LABEL_RE.search(label)
        or label.casefold() in {
            "document",
            "doc",
            "📄 document",
            "📁 document",
        }
    )


def _first_inline_button_position(message):

    markup = getattr(message, "reply_markup", None)

    inline_rows = getattr(markup, "inline_keyboard", None) or []

    if inline_rows and len(inline_rows[0]) > 0:
        return 0, 0

    return None


def _document_button_position(message):

    markup = getattr(message, "reply_markup", None)

    inline_rows = getattr(markup, "inline_keyboard", None) or []

    for row_index, row in enumerate(inline_rows):

        for column_index, button in enumerate(row):

            label = str(getattr(button, "text", "") or "")

            callback_data = getattr(button, "callback_data", None)

            if (
                _is_document_button_label(label)
                and callback_data is not None
            ):
                return row_index, column_index

    reply_rows = getattr(markup, "keyboard", None) or []

    for row_index, row in enumerate(reply_rows):

        for column_index, button in enumerate(row):

            label = str(getattr(button, "text", "") or "")

            if _is_document_button_label(label):
                return row_index, column_index

    return None


def _target_button_position(message):
    # Prefer the actual Document button. Only use the first inline button as
    # a compatibility fallback when the Rename Bot labels the menu but its
    # button text does not identify the media type.
    document_position = _document_button_position(message)
    if document_position is not None:
        return document_position

    if _SELECT_OUTPUT_TYPE_RE.search(_text_of(message)):
        return _first_inline_button_position(message)

    return None


# ---------------------------------------------------------
# SEND GETLINKAUTO ONLY ONCE
# ---------------------------------------------------------

async def _send_getlinkauto_once(client, state):

    async with _QUEUE_LOCK:

        latest = await _get_state()

        if not latest:
            return

        if (
            latest.get("getlinkauto_attempted")
            or latest.get("getlinkauto_sent")
        ):
            return

        latest["getlinkauto_attempted"] = True

        latest["getlinkauto_attempted_at"] = datetime.now(timezone.utc)

        await _save_state(latest)

    try:

        # /getlinkauto belongs in the Rename Bot's private chat, not the
        # Anime File Channel where the original media was uploaded.
        rename_bot_id = next(
            (
                int(item["rename_bot_id"])
                for item in (latest.get("files") or [])
                if item.get("rename_bot_id") is not None
            ),
            None,
        )
        if rename_bot_id is None:
            raise RuntimeError("Rename Bot chat id is missing from Task 2 state")

        sent_cmd = await client.send_message(
            rename_bot_id,
            "/getlinkauto",
        )

    except Exception as exc:

        async with _QUEUE_LOCK:

            current = await _get_state()

            if current:

                current["getlinkauto_failed"] = True
                current["getlinkauto_error"] = type(exc).__name__

                await _save_state(current)

        logger.exception("Task 2 /getlinkauto send failed")

        return

    async with _QUEUE_LOCK:

        current = await _get_state()

        if current:

            current["getlinkauto_sent"] = True

            current["getlinkauto_message_id"] = int(
                getattr(sent_cmd, "id", 0) or 0
            )

            current["getlinkauto_sent_at"] = datetime.now(timezone.utc)

            await _save_state(current)

    logger.info("Task 2 sent /getlinkauto once")


# ---------------------------------------------------------
# RENAME PROMPT HANDLER
# ---------------------------------------------------------

async def _handle_rename_prompt(client, message, settings):

    original_filename = extract_old_filename_prompt(
        _text_of(message)
    )

    if not original_filename:
        return False

    async with _QUEUE_LOCK:

        current = await _get_state()

        if not current:
            return False

        files = current.get("files") or []

        file_state = _find_prompt_file(
            files,
            original_filename,
        )

        if not file_state:
            return False

        template = settings.get("rename_format")

        if not template:

            logger.error(
                "Task 2 has no saved rename format; use /setrenameformat"
            )

            return True

        new_filename = _render_filename_with_fallback(
            original_filename,
            template,
            caption=str(file_state.get("source_caption") or ""),
        )

        if not new_filename:
            logger.error("Task 2 generated an empty filename")
            return True

        file_state["phase"] = "awaiting_document"
        file_state["prompt_message_id"] = int(message.id)
        file_state["generated_filename"] = new_filename
        file_state.pop("filename_reply_message_id", None)

        await _save_state(current)

    try:

        reply_message = await message.reply_text(
            new_filename,
            quote=True,
            parse_mode=None,
        )

    except Exception:

        async with _QUEUE_LOCK:

            current = await _get_state()

            if current:

                for item in current.get("files", []):

                    if int(item.get("prompt_message_id", -1)) == int(message.id):

                        item["phase"] = "awaiting_prompt"

                await _save_state(current)

        logger.exception(
            "Task 2 could not reply to prompt %s",
            message.id,
        )

        return True

    async with _QUEUE_LOCK:

        current = await _get_state()

        if current:

            reply_id = getattr(reply_message, "id", None)

            for item in current.get("files", []):

                if int(item.get("prompt_message_id", -1)) == int(message.id):

                    if reply_id is not None:
                        item["filename_reply_message_id"] = int(reply_id)

                    item["filename_replied_at"] = datetime.now(timezone.utc)

            await _save_state(current)

    logger.info(
        "Task 2 generated filename: %s",
        new_filename,
    )

    return True


# ---------------------------------------------------------
# DOCUMENT SELECTION FOR EACH FILE
# ---------------------------------------------------------

async def _handle_document_button(client, message):

    if not _target_button_position(message):
        return False

    position = _target_button_position(message)

    async with _QUEUE_LOCK:

        current = await _get_state()

        if not current:
            return False

        # Correlate this button message with the file whose filename reply
        # caused it. Fall back to FIFO for bots that send generic unlinked menus.
        waiting_file = _find_document_file(
            current.get("files") or [],
            message,
        )

        if not waiting_file:
            return False

        waiting_file["phase"] = "selecting_document"

        waiting_file["selection_message_id"] = int(message.id)

        await _save_state(current)

    try:

        await message.click(
            position[0],
            position[1],
            timeout=20,
        )

    except Exception:

        async with _QUEUE_LOCK:

            current = await _get_state()

            if current:

                for item in current.get("files", []):

                    if int(item.get("selection_message_id", -1)) == int(message.id):

                        item["phase"] = "awaiting_document"

                await _save_state(current)

        logger.exception(
            "Task 2 Document selection failed for message %s",
            message.id,
        )

        return True

    async with _QUEUE_LOCK:

        current = await _get_state()

        if current:

            for item in current.get("files", []):

                if int(item.get("selection_message_id", -1)) == int(message.id):

                    item["document_selected"] = True

                    item["document_selected_at"] = datetime.now(timezone.utc)

                    # Do not move the item backwards if the renamed output
                    # arrived while the callback click was still completing.
                    if item.get("phase") == "selecting_document":
                        item["phase"] = "waiting_output"

            await _save_state(current)

    # Only one /getlinkauto for the complete batch.
    await _send_getlinkauto_once(client, current or {})

    return True


# ---------------------------------------------------------
# FORWARD EACH COMPLETED RENAMED OUTPUT
# ---------------------------------------------------------

async def _handle_renamed_output(client, message):

    media_doc = getattr(message, "document", None)

    if media_doc is None:
        return False

    doc_name = getattr(media_doc, "file_name", None)

    if not doc_name:
        return False

    output_filename = Path(
        str(doc_name).replace("\\", "/")
    ).name

    msg_id = int(getattr(message, "id", 0) or 0)

    if msg_id <= 0:
        return False

    async with _QUEUE_LOCK:

        current = await _get_state()

        if not current:
            return False

        files = current.get("files") or []

        file_state = _find_output_file(
            files,
            output_filename,
        )

        if not file_state:
            return False

        seen = {
            int(x)
            for x in (file_state.get("seen_output_message_ids") or [])
        }

        if msg_id in seen or file_state.get("output_forwarded"):
            return True

        file_state["seen_output_message_ids"] = list(seen) + [msg_id]

        file_state["output_message_id"] = msg_id

        file_state["output_filename"] = output_filename

        file_state["phase"] = "forwarding_output"

        await _save_state(current)

        source_chat_id = int(file_state["source_chat_id"])

        rename_bot_id = int(file_state["rename_bot_id"])

    try:

        await client.forward_messages(
            chat_id=source_chat_id,
            from_chat_id=rename_bot_id,
            message_ids=msg_id,
        )

    except Exception:

        async with _QUEUE_LOCK:

            current = await _get_state()

            if current:

                for item in current.get("files", []):

                    if int(item.get("output_message_id", -1)) == msg_id:

                        item["phase"] = "waiting_output"

                        item["seen_output_message_ids"] = [
                            int(x)
                            for x in (
                                item.get("seen_output_message_ids") or []
                            )
                            if int(x) != msg_id
                        ]

                await _save_state(current)

        logger.exception(
            "Task 2 could not forward output %s",
            output_filename,
        )

        return True

    async with _QUEUE_LOCK:

        current = await _get_state()

        if current:

            for item in current.get("files", []):

                if int(item.get("output_message_id", -1)) == msg_id:

                    item["output_forwarded"] = True

                    item["phase"] = "complete"

                    item["completed_at"] = datetime.now(timezone.utc)

            unfinished = _unfinished_files(current)

            current["active"] = bool(unfinished)

            if not unfinished:
                current["phase"] = "complete"
                current["completed_at"] = datetime.now(timezone.utc)

            await _save_state(current)

    logger.info(
        "Task 2 forwarded renamed output: %s",
        output_filename,
    )

    return True


# ---------------------------------------------------------
# RENAME BOT HANDLER
# ---------------------------------------------------------

async def handle_rename_bot_message(client, message):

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

        if (
            chat_id != int(rename_bot_id)
            or sender_id != int(rename_bot_id)
        ):
            return

        if await _task3_owns_workflow():

            logger.info(
                "Task 2 stood aside because Task 3 owns the workflow"
            )

            return

        if await _handle_rename_prompt(client, message, settings):
            return

        if await _handle_document_button(client, message):
            return

        await _handle_renamed_output(client, message)

    except Exception:

        logger.exception(
            "Task 2 Rename Bot message handler failed"
        )


# ---------------------------------------------------------
# INSTALL PERSONAL ACCOUNT HANDLERS
# ---------------------------------------------------------

def install_personal_account_handlers(client) -> bool:

    if getattr(
        client,
        "_aniflix_task2_handlers_installed",
        False,
    ):
        return False

    from pyrogram import filters

    from pyrogram.handlers import (
        EditedMessageHandler,
        MessageHandler,
    )

    client.add_handler(
        MessageHandler(
            handle_anime_file,
            filters.channel,
        ),
        group=50,
    )

    client.add_handler(
        MessageHandler(
            handle_rename_bot_message,
            filters.private,
        ),
        group=50,
    )

    client.add_handler(
        EditedMessageHandler(
            handle_rename_bot_message,
            filters.private,
        ),
        group=50,
    )

    client._aniflix_task2_handlers_installed = True

    logger.info(
        "Task 2 personal-account handlers installed"
    )

    return True
