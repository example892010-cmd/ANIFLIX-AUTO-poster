"""Task 2: forward Anime File Channel uploads to Rename Bot, select Document,
send /getlinkauto once after the first selection, and forward completed outputs.
"""
from __future__ import annotations

import asyncio
import html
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
MAX_BATCH_FILES = 3
_QUEUE_LOCK = asyncio.Lock()
_CANCEL_COMMAND_RE = re.compile(r"^/canceljob(?:@\w+)?(?:\s|$)", re.IGNORECASE)
_HANDLED_CANCEL_MSG_IDS: set[int] = set()

_PROMPT_HEADER_RE = re.compile(r"(?is)Please\s+Enter\s+New\s+Filename\s*\.{3}")
_OLD_NAME_RE = re.compile(r"(?im)^\s*Old\s+File\s+Name\s*:-\s*(.+?)\s*$")
_SELECT_OUTPUT_TYPE_RE = re.compile(r"(?i)\bSelect\s+The\s+Output\s+File\s+Type\b")
_DOCUMENT_LABEL_RE = re.compile(r"(?i)(?:^|[\s\[\(\|•\-–—:]+)(?:doc|document)(?:[\s\]\)\|•\-–—:]+|$)")
_VIDEO_LABEL_RE = re.compile(r"(?i)(?:^|[\s\[\(\|•\-–—:]+)(?:vid|video)(?:[\s\]\)\|•\-–—:]+|$)")
_RES_P_RE = re.compile(r"(?<![A-Za-z0-9])(\d{2,4}[pP])(?![A-Za-z0-9])")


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


def _text_of(message) -> str:
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


def _is_canceljob_command(message) -> bool:
    text = _text_of(message).strip()
    return bool(_CANCEL_COMMAND_RE.match(text))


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
    return Path(str(left).replace("\\", "/")).name.casefold() == Path(
        str(right).replace("\\", "/")
    ).name.casefold()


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


def _render_filename_with_fallback(original_filename: str, template: str, caption: str = "") -> str:
    rendered = render_task2_filename(original_filename, template)
    if not rendered:
        return ""
    quality = _detect_quality(original_filename, caption)
    if quality:
        rendered = re.sub(r"(?i)\[\s*unknown\s*\]", f"[{quality}]", rendered)
        if "unknown" in parse_task2_filename(original_filename).get("quality", "").casefold():
            rendered = re.sub(r"(?i)(?<![A-Za-z0-9])unknown(?![A-Za-z0-9])", quality, rendered)
    return rendered


async def _task3_owns_workflow() -> bool:
    """Avoid sending the same source or Rename Bot prompt through Task 2."""
    try:
        from helper.personal_task3 import has_active_task

        return await has_active_task()
    except Exception:
        logger.exception("Could not inspect Task 3 state before Task 2 handling")
        return False


async def _get_state() -> Optional[dict[str, Any]]:
    return await _state().find_one({"_id": STATE_ID})


async def _save_state(doc: dict[str, Any]) -> None:
    payload = dict(doc)
    payload.pop("_id", None)
    payload["updated_at"] = datetime.now(timezone.utc)
    await _state().update_one({"_id": STATE_ID}, {"$set": payload}, upsert=True)


def _sync_active_item_fields(state_doc: dict[str, Any], index: int) -> None:
    items = list(state_doc.get("batch_items") or [])
    if 0 <= index < len(items):
        item = items[index]
        state_doc["current_index"] = index
        state_doc["source_message_id"] = int(item["source_message_id"])
        state_doc["source_filename"] = item["source_filename"]
        state_doc["source_caption"] = item.get("source_caption") or ""
        state_doc["generated_filename"] = item.get("generated_filename")
        state_doc["document_selected"] = bool(item.get("document_selected"))
        state_doc["output_forwarded"] = bool(item.get("output_forwarded"))
        state_doc["output_message_id"] = item.get("output_message_id")
        state_doc["output_filename"] = item.get("output_filename")


async def _forward_item_to_rename_bot(client, state_doc: dict[str, Any], index: int) -> bool:
    items = list(state_doc.get("batch_items") or [])
    if index < 0 or index >= len(items):
        return False
    item = items[index]
    try:
        await client.forward_messages(
            chat_id=int(state_doc["rename_bot_id"]),
            from_chat_id=int(state_doc["source_chat_id"]),
            message_ids=int(item["source_message_id"]),
        )
        logger.info(
            "Task 2 forwarded file %s/%s from channel %s (message %s) to Rename Bot %s",
            index + 1,
            len(items),
            state_doc["source_chat_id"],
            item["source_message_id"],
            state_doc["rename_bot_id"],
        )
        return True
    except Exception as exc:
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current and int(current.get("source_message_id", -1)) == int(item["source_message_id"]):
                current["active"] = False
                current["phase"] = "forward_failed"
                current["last_error"] = type(exc).__name__
                await _save_state(current)
        logger.exception("Task 2 could not forward channel message %s", item["source_message_id"])
        return False


async def handle_canceljob_command(client, message) -> None:
    """Handle /canceljob in the configured Anime File Channel."""
    try:
        if not _is_canceljob_command(message):
            return
        msg_id = int(getattr(message, "id", 0) or 0)
        if msg_id > 0:
            if msg_id in _HANDLED_CANCEL_MSG_IDS:
                return
            _HANDLED_CANCEL_MSG_IDS.add(msg_id)
            if len(_HANDLED_CANCEL_MSG_IDS) > 500:
                _HANDLED_CANCEL_MSG_IDS.clear()
                _HANDLED_CANCEL_MSG_IDS.add(msg_id)

        settings = await _settings().find_one({"_id": "primary"})
        if not settings:
            return
        source_chat_id = settings.get("anime_file_channel_id")
        if not source_chat_id:
            return
        if int(getattr(getattr(message, "chat", None), "id", 0)) != int(source_chat_id):
            return

        cancelled_name = ""
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current and current.get("active") and current.get("phase") not in {None, "idle", "complete", "cancelled"}:
                cancelled_name = str(current.get("source_filename") or "")
                current["active"] = False
                current["phase"] = "cancelled"
                current["cancelled_at"] = datetime.now(timezone.utc)
                await _save_state(current)

        if cancelled_name:
            reply_text = f"🛑 Cancelled active rename job: <code>{html.escape(cancelled_name)}</code>"
        else:
            reply_text = "ℹ️ No active rename job to cancel."

        try:
            await message.reply_text(reply_text, quote=True, parse_mode="HTML")
        except Exception:
            await client.send_message(int(source_chat_id), reply_text, parse_mode="HTML")
    except Exception:
        logger.exception("Task 2 /canceljob handler failed")


async def handle_anime_file(client, message) -> None:
    """Forward up to MAX_BATCH_FILES files sequentially when Task 2 is active or idle."""
    try:
        if _is_canceljob_command(message):
            await handle_canceljob_command(client, message)
            return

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
        caption = str(getattr(message, "caption", None) or "")
        msg_id = int(getattr(message, "id", 0) or 0)

        state = _state()
        await state.update_one(
            {"_id": STATE_ID},
            {"$setOnInsert": {"active": False, "phase": "idle"}},
            upsert=True,
        )

        forward_now_index: Optional[int] = None
        async with _QUEUE_LOCK:
            current = await _get_state()
            seen_ids = {int(x) for x in (current.get("seen_source_message_ids") or [])} if current else set()
            if msg_id in seen_ids:
                return

            new_entry = {
                "source_message_id": msg_id,
                "source_filename": source_filename,
                "source_caption": caption,
                "generated_filename": None,
                "document_selected": False,
                "output_forwarded": False,
                "output_message_id": None,
                "output_filename": None,
            }

            if not current or not current.get("active") or current.get("phase") in {None, "idle", "complete", "forward_failed", "cancelled"}:
                seen_ids.add(msg_id)
                new_state = {
                    "_id": STATE_ID,
                    "active": True,
                    "phase": "awaiting_prompt",
                    "source_chat_id": int(source_chat_id),
                    "rename_bot_id": int(rename_bot_id),
                    "started_at": datetime.now(timezone.utc),
                    "last_source_message_id": msg_id,
                    "seen_source_message_ids": list(seen_ids),
                    "batch_items": [new_entry],
                    "current_index": 0,
                    "output_forwarded": False,
                    "seen_output_message_ids": [],
                }
                _sync_active_item_fields(new_state, 0)
                await _save_state(new_state)
                forward_now_index = 0
                active_doc = new_state
            else:
                items = list(current.get("batch_items") or [])
                if not items and current.get("source_message_id"):
                    items.append({
                        "source_message_id": int(current["source_message_id"]),
                        "source_filename": current.get("source_filename") or "",
                        "source_caption": current.get("source_caption") or "",
                        "generated_filename": current.get("generated_filename"),
                        "document_selected": bool(current.get("document_selected")),
                        "output_forwarded": bool(current.get("output_forwarded")),
                        "output_message_id": current.get("output_message_id"),
                        "output_filename": current.get("output_filename"),
                    })
                if len(items) >= MAX_BATCH_FILES:
                    logger.info("Task 2 ignored extra channel file %s (batch limit %s reached)", msg_id, MAX_BATCH_FILES)
                    return

                items.append(new_entry)
                seen_ids.add(msg_id)
                current["batch_items"] = items
                current["seen_source_message_ids"] = list(seen_ids)
                current["last_source_message_id"] = msg_id
                await _save_state(current)
                logger.info("Task 2 queued batch file %s/%s (message %s)", len(items), MAX_BATCH_FILES, msg_id)
                active_doc = current

        if forward_now_index is not None:
            await _forward_item_to_rename_bot(client, active_doc, forward_now_index)
    except Exception:
        logger.exception("Task 2 channel-file handler failed")


def _is_document_button_label(raw_label: str) -> bool:
    label = str(raw_label or "").strip()
    if not label or _VIDEO_LABEL_RE.search(label):
        return False
    return bool(
        _DOCUMENT_LABEL_RE.search(label)
        or label.casefold() in {"document", "doc", "📄 document", "📁 document"}
    )


def _first_inline_button_position(message) -> Optional[tuple[int, int]]:
    markup = getattr(message, "reply_markup", None)
    inline_rows = getattr(markup, "inline_keyboard", None) or []
    if inline_rows and len(inline_rows[0]) > 0:
        return 0, 0
    return None


def _document_button_position(message) -> Optional[tuple[int, int]]:
    markup = getattr(message, "reply_markup", None)
    inline_rows = getattr(markup, "inline_keyboard", None) or []
    for row_index, row in enumerate(inline_rows):
        for column_index, button in enumerate(row):
            label = str(getattr(button, "text", "") or "")
            callback_data = getattr(button, "callback_data", None)
            if _is_document_button_label(label) and callback_data is not None:
                return row_index, column_index

    reply_rows = getattr(markup, "keyboard", None) or []
    for row_index, row in enumerate(reply_rows):
        for column_index, button in enumerate(row):
            label = str(getattr(button, "text", "") or "")
            if _is_document_button_label(label):
                return row_index, column_index
    return None


def _target_button_position(message) -> Optional[tuple[int, int]]:
    """Click the first inline button on 'Select The Output File Type'; else Document."""
    if _SELECT_OUTPUT_TYPE_RE.search(_text_of(message)):
        first_inline = _first_inline_button_position(message)
        if first_inline is not None:
            return first_inline
    return _document_button_position(message)


async def _send_getlinkauto_once(client, state: dict[str, Any]) -> dict[str, Any]:
    """Send /getlinkauto once to the Anime File Channel after first Document selection."""
    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or not latest.get("active"):
            return state
        if latest.get("getlinkauto_attempted") or latest.get("getlinkauto_sent"):
            return latest
        latest["getlinkauto_attempted"] = True
        latest["getlinkauto_attempted_at"] = datetime.now(timezone.utc)
        await _save_state(latest)

    try:
        sent_cmd = await client.send_message(int(latest["source_chat_id"]), "/getlinkauto")
    except Exception as exc:
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current:
                current["getlinkauto_failed"] = True
                current["getlinkauto_error"] = type(exc).__name__
                await _save_state(current)
        logger.exception("Task 2 one-time /getlinkauto send failed")
        return latest

    async with _QUEUE_LOCK:
        current = await _get_state()
        if current:
            current["getlinkauto_sent"] = True
            current["getlinkauto_message_id"] = int(getattr(sent_cmd, "id", 0) or 0)
            current["getlinkauto_sent_at"] = datetime.now(timezone.utc)
            await _save_state(current)
            logger.info("Task 2 sent /getlinkauto once after first Document selection")
            return current
    return latest


async def _handle_rename_prompt(client, message, settings) -> bool:
    prompt_text = _text_of(message)
    original_filename = extract_old_filename_prompt(prompt_text)
    if not original_filename:
        return False

    async with _QUEUE_LOCK:
        current = await _get_state()
        if not current or not current.get("active") or current.get("phase") != "awaiting_prompt":
            return False

        expected_filename = current.get("source_filename")
        if expected_filename and not str(expected_filename).startswith("telegram_file_"):
            if not _same_filename(expected_filename, original_filename):
                logger.warning("Task 2 ignored Rename Bot prompt: old filename did not match active file")
                return True

        template = settings.get("rename_format")
        if not template:
            logger.error("Task 2 has no saved rename format; set it with /setrenameformat")
            return True

        caption = str(current.get("source_caption") or "")
        new_filename = _render_filename_with_fallback(original_filename, template, caption=caption)
        if not new_filename:
            logger.error("Task 2 rendered an empty filename; no reply was sent")
            return True

        idx = int(current.get("current_index", 0))
        items = list(current.get("batch_items") or [])
        if 0 <= idx < len(items):
            items[idx]["generated_filename"] = new_filename
            current["batch_items"] = items

        current["phase"] = "responding"
        current["prompt_message_id"] = int(message.id)
        current["generated_filename"] = new_filename
        await _save_state(current)

    try:
        await message.reply_text(new_filename, quote=True, parse_mode=None)
    except Exception:
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current and current.get("phase") == "responding" and int(current.get("prompt_message_id", -1)) == int(message.id):
                current["phase"] = "awaiting_prompt"
                await _save_state(current)
        logger.exception("Task 2 could not reply to Rename Bot prompt %s", message.id)
        return True

    async with _QUEUE_LOCK:
        current = await _get_state()
        if current and current.get("phase") == "responding" and int(current.get("prompt_message_id", -1)) == int(message.id):
            current["phase"] = "awaiting_document"
            current["filename_replied_at"] = datetime.now(timezone.utc)
            await _save_state(current)
    logger.info("Task 2 replied with generated filename to Rename Bot prompt %s: %s", message.id, new_filename)
    return True


async def _handle_document_button(client, message) -> bool:
    async with _QUEUE_LOCK:
        current = await _get_state()
        if not current or not current.get("active") or current.get("phase") != "awaiting_document":
            return False
        position = _target_button_position(message)
        if position is None:
            return False
        current["phase"] = "selecting_document"
        current["selection_message_id"] = int(message.id)
        await _save_state(current)

    try:
        await message.click(position[0], position[1], timeout=20)
    except Exception:
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current and current.get("phase") == "selecting_document":
                current["phase"] = "awaiting_document"
                await _save_state(current)
        logger.exception("Task 2 could not click Document button on Rename Bot message %s", message.id)
        return True

    async with _QUEUE_LOCK:
        current = await _get_state()
        if not current or current.get("phase") != "selecting_document":
            return True
        idx = int(current.get("current_index", 0))
        items = list(current.get("batch_items") or [])
        if 0 <= idx < len(items):
            items[idx]["document_selected"] = True
            current["batch_items"] = items
        current["document_selected"] = True
        current["document_selected_at"] = datetime.now(timezone.utc)
        current["phase"] = "waiting_output"
        await _save_state(current)

    await _send_getlinkauto_once(client, current)
    return True


async def _handle_renamed_output(client, message) -> bool:
    media_doc = getattr(message, "document", None)
    if media_doc is None:
        return False
    doc_name = getattr(media_doc, "file_name", None)
    if not doc_name:
        return False
    doc_basename = Path(str(doc_name).replace("\\", "/")).name
    msg_id = int(getattr(message, "id", 0) or 0)
    if msg_id <= 0:
        return False

    next_index_to_send: Optional[int] = None
    doc_to_forward: Optional[dict[str, Any]] = None

    async with _QUEUE_LOCK:
        current = await _get_state()
        if not current or not current.get("active"):
            return False
        if current.get("phase") not in {"waiting_output", "awaiting_document", "selecting_document"}:
            return False

        seen = {int(x) for x in (current.get("seen_output_message_ids") or [])}
        if msg_id in seen:
            return True

        expected = str(current.get("generated_filename") or "").strip()
        if expected and Path(expected.replace("\\", "/")).name.casefold() != doc_basename.casefold():
            return False

        seen_list = list(current.get("seen_output_message_ids") or [])
        seen_list.append(msg_id)
        current["seen_output_message_ids"] = seen_list
        current["output_message_id"] = msg_id
        current["output_filename"] = doc_basename
        await _save_state(current)
        doc_to_forward = dict(current)

    try:
        await client.forward_messages(
            chat_id=int(doc_to_forward["source_chat_id"]),
            from_chat_id=int(doc_to_forward["rename_bot_id"]),
            message_ids=msg_id,
        )
    except Exception:
        logger.exception("Task 2 could not forward renamed document %s", doc_basename)
        return True

    async with _QUEUE_LOCK:
        final_state = await _get_state()
        if final_state:
            idx = int(final_state.get("current_index", 0))
            items = list(final_state.get("batch_items") or [])
            if 0 <= idx < len(items):
                items[idx]["output_forwarded"] = True
                items[idx]["output_message_id"] = msg_id
                items[idx]["output_filename"] = doc_basename
                final_state["batch_items"] = items

            next_idx = idx + 1
            if next_idx < len(items):
                final_state["phase"] = "awaiting_prompt"
                final_state["output_forwarded"] = False
                final_state["generated_filename"] = None
                final_state["document_selected"] = False
                _sync_active_item_fields(final_state, next_idx)
                await _save_state(final_state)
                next_index_to_send = next_idx
            else:
                final_state["output_forwarded"] = True
                final_state["active"] = False
                final_state["phase"] = "idle"
                final_state["completed_at"] = datetime.now(timezone.utc)
                await _save_state(final_state)

    logger.info("Task 2 forwarded renamed document %s to channel %s", doc_basename, doc_to_forward["source_chat_id"])

    if next_index_to_send is not None:
        latest_doc = await _get_state()
        if latest_doc:
            await _forward_item_to_rename_bot(client, latest_doc, next_index_to_send)
    return True


async def handle_rename_bot_message(client, message) -> None:
    """Handle Rename Bot prompts, Document selection, and completed output forwarding."""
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
            logger.info("Task 2 stood aside because Task 3 owns the active Rename Bot workflow")
            return

        if await _handle_rename_prompt(client, message, settings):
            return
        if await _handle_document_button(client, message):
            return
        await _handle_renamed_output(client, message)
    except Exception:
        logger.exception("Task 2 Rename Bot message handler failed")


def install_personal_account_handlers(client) -> bool:
    """Attach Task 2 handlers once to the logged-in personal Telegram client."""
    if getattr(client, "_aniflix_task2_handlers_installed", False):
        return False
    from pyrogram import filters
    from pyrogram.handlers import EditedMessageHandler, MessageHandler

    client.add_handler(MessageHandler(handle_anime_file, filters.channel), group=50)
    client.add_handler(MessageHandler(handle_rename_bot_message, filters.private), group=50)
    client.add_handler(EditedMessageHandler(handle_rename_bot_message, filters.private), group=50)
    client._aniflix_task2_handlers_installed = True
    logger.info("Task 2 personal-account handlers installed")
    return True
