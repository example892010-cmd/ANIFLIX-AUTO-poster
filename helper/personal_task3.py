"""Task 3: sequential Document selection, output collection and live progress posts.

The personal Telegram account handles Rename Bot prompts/buttons/files. The main
ANIFLIX bot publishes and edits progress messages in already-configured channels.
No encoding or upload progress is fabricated: percentages are copied from the
configured Rename Bot's progress messages. CPU/RAM decorations are explicitly
labelled as simulated display values.
"""
from __future__ import annotations

import asyncio
import html
import logging
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from helper.file_names import normalize_anime_title
from helper.personal_task2 import extract_old_filename_prompt, _media_filename, _same_filename
from helper.task2_filename import parse_task2_filename, render_task2_filename

logger = logging.getLogger(__name__)

SETTINGS_COLLECTION = "anime_autopost_settings"
STATE_COLLECTION = "anime_autopost_task3_state"
STATE_ID = "primary"
QUALITY_ORDER = ("480p", "720p", "1080p")
MAX_BATCH_FILES = 3
_QUEUE_LOCK = asyncio.Lock()
_PROGRESS_LOCK = asyncio.Lock()

_QUALITY_ALIASES = {
    "480p": re.compile(r"(?i)480\s*[pᴘ]"),
    "720p": re.compile(r"(?i)720\s*[pᴘ]"),
    "1080p": re.compile(r"(?i)1080\s*[pᴘ]"),
}
_PERCENT_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%")
_DONE_RE = re.compile(r"(?i)(\d+)\s*/\s*(\d+)\s*Done")


def _database():
    from helper.database import codeflixbots
    return codeflixbots.codeflixbots


def _settings_collection():
    return _database()[SETTINGS_COLLECTION]


def _state_collection():
    return _database()[STATE_COLLECTION]


def _text_of(message) -> str:
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


def _media_quality(filename: str) -> str:
    parsed = parse_task2_filename(filename)
    quality = str(parsed.get("quality") or "").lower()
    return quality if quality in QUALITY_ORDER else ""


def _file_identity(filename: str) -> tuple[str, str, str]:
    fields = parse_task2_filename(filename)
    return (
        normalize_anime_title(fields.get("title", "")),
        str(fields.get("season") or "XX").casefold(),
        str(fields.get("episode") or "XX").casefold(),
    )


def _item_for_message(message) -> Optional[dict[str, Any]]:
    filename = _media_filename(message)
    if not filename:
        return None
    quality = _media_quality(filename)
    if not quality:
        logger.info("Task 3 ignored file without a supported 480p/720p/1080p quality: %s", filename)
        return None
    fields = parse_task2_filename(filename)
    return {
        "source_message_id": int(message.id),
        "source_filename": filename,
        "quality": quality,
        "title": fields.get("title") or Path(filename).stem,
        "season": fields.get("season") or "XX",
        "episode": fields.get("episode") or "XX",
        "generated_filename": None,
        "document_selected": False,
        "output_message_id": None,
    }


def _bar(percent: float, width: int = 10) -> str:
    value = max(0.0, min(100.0, float(percent)))
    filled = int(round(value / 100 * width))
    return "▓" * filled + "░" * (width - filled)


def parse_progress_payload(text: str) -> dict[str, Any]:
    """Extract only percentages explicitly present in a Rename Bot status message."""
    content = str(text or "")
    if not content.strip():
        return {}

    per_quality: dict[str, float] = {}
    detail_lines: dict[str, str] = {}
    lines = content.splitlines()
    for index, line in enumerate(lines):
        for quality, pattern in _QUALITY_ALIASES.items():
            if quality in per_quality or not pattern.search(line):
                continue
            matches = list(_PERCENT_RE.finditer(line))
            if not matches:
                continue
            value = float(matches[-1].group(1))
            per_quality[quality] = max(0.0, min(100.0, value))
            detail = ""
            if index + 1 < len(lines):
                next_line = lines[index + 1].strip()
                if any(token in next_line.casefold() for token in ("mb", "kb/s", "mb/s", "×", "x enc", "eta")):
                    detail = next_line
            detail_lines[quality] = detail

    # The first aggregate percentage appears before the per-quality rows in the
    # supplied Rename Bot layout. Never substitute an invented timer percentage.
    first_quality_line = next(
        (
            i for i, line in enumerate(lines)
            if _PERCENT_RE.search(line) and any(p.search(line) for p in _QUALITY_ALIASES.values())
        ),
        len(lines),
    )
    summary_text = "\n".join(lines[:first_quality_line])
    overall_match = _PERCENT_RE.search(summary_text)
    overall = float(overall_match.group(1)) if overall_match else None
    if overall is not None:
        overall = max(0.0, min(100.0, overall))

    done_match = _DONE_RE.search(summary_text)
    done = int(done_match.group(1)) if done_match else None
    total = int(done_match.group(2)) if done_match else None

    # Capture the optional encoder/uploader counter exactly as supplied.
    workload_match = re.search(r"(?i)(\d+\s*[×x]\s*Enc\s*\+\s*\d+\s*[×x]\s*Up)", summary_text)
    workload = workload_match.group(1) if workload_match else ""
    return {
        "overall": overall,
        "per_quality": per_quality,
        "details": detail_lines,
        "done": done,
        "total": total,
        "workload": workload,
    }


def _simulated_metrics() -> str:
    """Decorative values only; they are clearly identified as simulated."""
    cpu = random.uniform(28.0, 94.0)
    total_ram = 31.3
    used_ram = random.uniform(7.5, 18.5)
    ram_percent = used_ram / total_ram * 100
    return (
        f"📊 CPU: {cpu:.1f}% | RAM: {used_ram:.1f}/{total_ram:.1f} GB "
        f"({ram_percent:.1f}%) <i>(simulated display)</i>"
    )


def _elapsed_label(started_at) -> str:
    now = datetime.now(timezone.utc)
    if isinstance(started_at, datetime):
        start = started_at if started_at.tzinfo else started_at.replace(tzinfo=timezone.utc)
        seconds = max(0, int((now - start).total_seconds()))
    else:
        seconds = 0
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def build_progress_post(state: dict[str, Any]) -> str:
    """Render the sample-style progress card from actual parsed progress values."""
    first = (state.get("items") or [{}])[0]
    title = html.escape(str(first.get("title") or "Anime"))
    season = str(first.get("season") or "XX")
    episode = str(first.get("episode") or "XX")
    season_label = f"S{html.escape(season)}" if season != "XX" else ""
    episode_label = f"EP{html.escape(episode)}" if episode != "XX" else ""
    details = state.get("progress_details") or {}
    progress = state.get("progress_by_quality") or {}
    overall = state.get("overall_progress")
    if overall is None:
        # Unreported qualities remain at 0 until Rename Bot supplies their values.
        overall = sum(float(progress.get(q, 0)) for q in QUALITY_ORDER) / len(QUALITY_ORDER)
    overall = max(0.0, min(100.0, float(overall)))

    done = state.get("progress_done")
    total = state.get("progress_total")
    if done is None:
        done = sum(1 for q in QUALITY_ORDER if float(progress.get(q, 0)) >= 100)
    if total is None:
        total = MAX_BATCH_FILES
    workload = state.get("progress_workload") or ""
    workload_part = f" • {html.escape(workload)}" if workload else ""

    lines = [
        f"⚡ <b>Anime Post Progress</b> ⠋ [{_elapsed_label(state.get('started_at'))}]",
        "",
        f"▸ <b>{title} {season_label} {episode_label} 480p, 720p, 1080p</b>".replace("  ", " ").strip(),
        f"<b>{_bar(overall)} {overall:.0f}% • {int(done)}/{int(total)} Done{workload_part}</b>",
        "",
    ]
    labels = {"480p": "480ᴘ", "720p": "720ᴘ", "1080p": "1080ᴘ"}
    items_by_quality = {item.get("quality"): item for item in state.get("items") or []}
    for quality in QUALITY_ORDER:
        value = max(0.0, min(100.0, float(progress.get(quality, 0))))
        lines.append(f"<b>{'1️⃣' if quality == '480p' else '2️⃣' if quality == '720p' else '3️⃣'} {labels[quality]} [{_bar(value, 8)}] {value:.0f}%</b>")
        item = items_by_quality.get(quality) or {}
        rename_seconds = item.get("rename_duration_seconds")
        if rename_seconds is not None:
            lines.append(f"   Rename response: {int(rename_seconds)}s")
        metric = str(details.get(quality) or "").strip()
        if metric:
            lines.append(f"   {html.escape(metric)}")
    lines.extend(["", _simulated_metrics()])
    return "\n".join(lines)


async def _get_state():
    return await _state_collection().find_one({"_id": STATE_ID})


async def _save_state(state: dict[str, Any]):
    document = dict(state)
    document.pop("_id", None)  # MongoDB _id is immutable; it belongs in the filter only.
    document["updated_at"] = datetime.now(timezone.utc)
    await _state_collection().update_one(
        {"_id": STATE_ID}, {"$set": document}, upsert=True
    )


async def _forward_source_item(client, state: dict[str, Any], index: int) -> bool:
    items = state.get("items") or []
    if index < 0 or index >= len(items):
        return False
    item = items[index]
    try:
        await client.forward_messages(
            chat_id=int(state["rename_bot_id"]),
            from_chat_id=int(state["source_chat_id"]),
            message_ids=int(item["source_message_id"]),
        )
    except Exception as exc:
        state["phase"] = "forward_failed"
        state["last_error"] = type(exc).__name__
        await _save_state(state)
        logger.exception("Task 3 could not forward source file %s", item.get("source_message_id"))
        return False
    state["phase"] = "awaiting_prompt"
    state["current_index"] = index
    state["items"][index]["forwarded_at"] = datetime.now(timezone.utc)
    await _save_state(state)
    logger.info("Task 3 forwarded file %s/%s to Rename Bot", index + 1, len(items))
    return True


async def handle_anime_file(client, message) -> None:
    """Queue up to three matching resolution files and forward them sequentially."""
    try:
        settings = await _settings_collection().find_one({"_id": "primary"})
        if not settings:
            return
        source_chat_id = settings.get("anime_file_channel_id")
        rename_bot_id = settings.get("rename_bot_id")
        if not source_chat_id or not rename_bot_id:
            return
        if int(getattr(message.chat, "id", 0)) != int(source_chat_id):
            return

        item = _item_for_message(message)
        if not item:
            return

        dispatch = None
        async with _QUEUE_LOCK:
            state = await _get_state()
            phase = (state or {}).get("phase")
            if state and phase == "waiting_outputs":
                logger.info("Task 3 ignored a new source upload while waiting for Rename Bot outputs")
                return
            if state and phase == "complete":
                completed_names = {str(value).casefold() for value in state.get("completed_output_filenames", [])}
                if item["source_filename"].casefold() in completed_names:
                    return

            if not state or phase in {None, "complete", "idle"}:
                state = {
                    "_id": STATE_ID,
                    "phase": "sending_file",
                    "source_chat_id": int(source_chat_id),
                    "rename_bot_id": int(rename_bot_id),
                    "items": [item],
                    "current_index": 0,
                    "selected_count": 0,
                    "outputs_forwarded": [],
                    "seen_output_message_ids": [],
                    "progress_by_quality": {},
                    "progress_details": {},
                    "progress_posts": [],
                    "started_at": datetime.now(timezone.utc),
                    "batch_identity": list(_file_identity(item["source_filename"])),
                }
                await _save_state(state)
                dispatch = 0
            else:
                items = list(state.get("items") or [])
                if any(int(existing.get("source_message_id", -1)) == int(item["source_message_id"]) for existing in items):
                    return
                if len(items) >= MAX_BATCH_FILES:
                    logger.info("Task 3 ignored an extra source file because the three-file batch is full")
                    return
                if list(_file_identity(item["source_filename"])) != list(state.get("batch_identity") or []):
                    logger.info("Task 3 ignored a file that does not match the current anime/season/episode batch")
                    return
                if any(existing.get("quality") == item["quality"] for existing in items):
                    logger.info("Task 3 ignored a duplicate %s source quality", item["quality"])
                    return
                items.append(item)
                state["items"] = items
                if phase == "awaiting_more_files":
                    dispatch = len(items) - 1
                    state["current_index"] = dispatch
                    state["phase"] = "sending_file"
                await _save_state(state)

        if dispatch is not None:
            await _forward_source_item(client, state, dispatch)
    except Exception:
        logger.exception("Task 3 source-channel handler failed")


async def _handle_rename_prompt(client, message, settings, state) -> bool:
    original_filename = extract_old_filename_prompt(_text_of(message))
    if not original_filename:
        return False
    if not state or state.get("phase") != "awaiting_prompt":
        # The bot may edit the original prompt to attach its Document/Video
        # keyboard after the filename reply. Let the button handler inspect it.
        return False

    index = int(state.get("current_index", 0))
    items = list(state.get("items") or [])
    if index >= len(items):
        return True
    expected = str(items[index].get("source_filename") or "")
    if expected and not expected.startswith("telegram_file_") and not _same_filename(expected, original_filename):
        logger.warning("Task 3 ignored prompt whose old filename does not match the active source file")
        return True

    template = settings.get("rename_format")
    if not template:
        logger.error("Task 3 has no saved rename format; set it with /setrenameformat")
        return True
    new_filename = render_task2_filename(original_filename, template)
    if not new_filename:
        logger.error("Task 3 rendered an empty filename")
        return True

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") != "awaiting_prompt" or int(latest.get("current_index", -1)) != index:
            return True
        latest["phase"] = "responding"
        latest["prompt_message_id"] = int(message.id)
        await _save_state(latest)

    try:
        await message.reply_text(new_filename, quote=True, parse_mode=None)
    except Exception:
        async with _QUEUE_LOCK:
            latest = await _get_state()
            if latest and latest.get("phase") == "responding" and int(latest.get("prompt_message_id", -1)) == int(message.id):
                latest["phase"] = "awaiting_prompt"
                await _save_state(latest)
        logger.exception("Task 3 could not reply to Rename Bot filename prompt %s", message.id)
        return True

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if latest and latest.get("phase") == "responding" and int(latest.get("prompt_message_id", -1)) == int(message.id):
            latest_items = list(latest.get("items") or [])
            if index < len(latest_items):
                replied_at = datetime.now(timezone.utc)
                latest_items[index]["generated_filename"] = new_filename
                latest_items[index]["filename_replied_at"] = replied_at
                forwarded_at = latest_items[index].get("forwarded_at")
                if isinstance(forwarded_at, datetime):
                    if forwarded_at.tzinfo is None:
                        forwarded_at = forwarded_at.replace(tzinfo=timezone.utc)
                    latest_items[index]["rename_duration_seconds"] = max(
                        0, int((replied_at - forwarded_at).total_seconds())
                    )
            latest["items"] = latest_items
            latest["phase"] = "awaiting_document"
            await _save_state(latest)
    logger.info("Task 3 generated filename for file %s: %s", index + 1, new_filename)
    return True


def _document_button_position(message):
    """Find a Document button in either inline or normal reply keyboards."""
    markup = getattr(message, "reply_markup", None)
    inline_rows = getattr(markup, "inline_keyboard", None) or []
    for row_index, row in enumerate(inline_rows):
        for column_index, button in enumerate(row):
            label = str(getattr(button, "text", "") or "").strip().casefold()
            callback_data = getattr(button, "callback_data", None)
            if re.search(r"\bdocument\b", label) and callback_data is not None:
                return row_index, column_index

    # A few Rename Bots use a ReplyKeyboardMarkup instead of inline callbacks.
    # Message.click() also handles those buttons by sending their visible label.
    reply_rows = getattr(markup, "keyboard", None) or []
    for row_index, row in enumerate(reply_rows):
        for column_index, button in enumerate(row):
            label = str(getattr(button, "text", "") or "").strip().casefold()
            if re.search(r"\bdocument\b", label):
                return row_index, column_index
    return None


async def _finish_document_selection(client, state, index: int) -> None:
    items = list(state.get("items") or [])
    if index >= len(items):
        return
    items[index]["document_selected"] = True
    items[index]["document_selected_at"] = datetime.now(timezone.utc)
    state["items"] = items
    state["selected_count"] = sum(1 for item in items if item.get("document_selected"))

    next_index = index + 1
    if next_index < len(items):
        state["current_index"] = next_index
        state["phase"] = "sending_file"
        await _save_state(state)
        await _forward_source_item(client, state, next_index)
        return

    if state["selected_count"] < MAX_BATCH_FILES:
        state["phase"] = "awaiting_more_files"
        await _save_state(state)
        logger.info("Task 3 selected Document for %s file(s); waiting for the next source upload", state["selected_count"])
        return

    # All three selections completed: send /getlinkauto automatically to the
    # configured Anime File Channel using the logged-in personal account.
    # Mark the state as ready before sending the command so an immediate
    # Rename Bot response cannot race ahead of the waiting-output listener.
    state["phase"] = "waiting_outputs"
    state["getlinkauto_sending"] = True
    state["getlinkauto_sent_at"] = datetime.now(timezone.utc)
    await _save_state(state)
    try:
        command_message = await client.send_message(int(state["source_chat_id"]), "/getlinkauto")
    except Exception as exc:
        state["phase"] = "getlinkauto_failed"
        state["last_error"] = type(exc).__name__
        await _save_state(state)
        logger.exception("Task 3 could not automatically send /getlinkauto to Anime File Channel")
        return
    state["getlinkauto_message_id"] = int(getattr(command_message, "id", 0) or 0)
    state["getlinkauto_sending"] = False
    await _save_state(state)
    logger.info("Task 3 sent /getlinkauto after all three Document selections")


async def _handle_document_selection(client, message, state) -> bool:
    if not state or state.get("phase") != "awaiting_document":
        return False
    position = _document_button_position(message)
    if position is None:
        return False
    index = int(state.get("current_index", 0))
    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") != "awaiting_document" or int(latest.get("current_index", -1)) != index:
            return True
        latest["phase"] = "selecting_document"
        latest["selection_message_id"] = int(message.id)
        await _save_state(latest)
    try:
        # Message.click() sends the callback for the actual Document button.
        await message.click(position[0], position[1], timeout=20)
    except Exception as exc:
        async with _QUEUE_LOCK:
            latest = await _get_state()
            if latest and latest.get("phase") == "selecting_document" and int(latest.get("selection_message_id", -1)) == int(message.id):
                latest["phase"] = "document_selection_failed"
                latest["last_error"] = type(exc).__name__
                await _save_state(latest)
        logger.exception("Task 3 could not click the Document option on Rename Bot message %s", message.id)
        return True

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") != "selecting_document" or int(latest.get("selection_message_id", -1)) != int(message.id):
            return True
        await _finish_document_selection(client, latest, index)
    return True


async def _progress_targets(state) -> list[Any]:
    database = _database()
    first = (state.get("items") or [{}])[0]
    title = str(first.get("title") or "")
    title_key = normalize_anime_title(title)
    routes = database["anime_routes"]
    route = await routes.find_one({"title_key": title_key}) if title_key else None
    if route is None and title.strip():
        # Support older route documents that saved the title before title_key existed.
        route = await routes.find_one({
            "title": {"$regex": "^" + re.escape(title.strip()) + "$", "$options": "i"}
        })

    targets: list[Any] = []
    global_doc = await database["ongoing_channel_settings"].find_one({"_id": "global"}) or {}
    for channel in global_doc.get("channels") or []:
        if channel.get("active", True) is False:
            continue
        target = channel.get("chat_id", channel.get("target"))
        if target is not None and str(target).strip():
            if isinstance(target, str) and target.lstrip("-").isdigit():
                target = int(target)
            targets.append(target)

    if route:
        if route.get("individual_channel"):
            targets.append(route["individual_channel"])
        ongoing = route.get("ongoing_channels") or ([route.get("ongoing_channel")] if route.get("ongoing_channel") else [])
        targets.extend(value for value in ongoing if value is not None)

    unique: list[Any] = []
    seen = set()
    for target in targets:
        key = str(target).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(target)
    return unique


async def _publish_or_edit_progress(state) -> None:
    personal_client = None
    try:
        from helper.personal_account import personal_account_manager
        personal_client = personal_account_manager.client
    except Exception:
        pass
    bot_client = getattr(personal_client, "_aniflix_bot_client", None) if personal_client else None
    if bot_client is None or not getattr(bot_client, "is_connected", True):
        logger.warning("Task 3 progress update received, but the main ANIFLIX bot client is unavailable")
        return

    targets = await _progress_targets(state)
    if not targets:
        logger.info("Task 3 found no configured Ongoing/Anime channel for progress publication")
        return

    text = build_progress_post(state)
    posts = list(state.get("progress_posts") or [])
    indexed = {str(item.get("chat_id")): item for item in posts}
    updated_posts = list(posts)
    for target in targets:
        key = str(target)
        current = indexed.get(key)
        try:
            if current:
                try:
                    await bot_client.edit_message_text(
                        chat_id=target,
                        message_id=int(current["message_id"]),
                        text=text,
                        parse_mode="html",
                        disable_web_page_preview=True,
                    )
                except Exception as edit_error:
                    if "MESSAGE_NOT_MODIFIED" in str(edit_error).upper():
                        continue
                    logger.warning("Task 3 could not edit progress post in %s (%s); creating a fresh post", target, type(edit_error).__name__)
                    sent = await bot_client.send_message(
                        chat_id=target,
                        text=text,
                        parse_mode="html",
                        disable_web_page_preview=True,
                    )
                    replacement = {"chat_id": target, "message_id": int(sent.id)}
                    updated_posts = [item for item in updated_posts if str(item.get("chat_id")) != key]
                    updated_posts.append(replacement)
            else:
                sent = await bot_client.send_message(
                    chat_id=target,
                    text=text,
                    parse_mode="html",
                    disable_web_page_preview=True,
                )
                updated_posts.append({"chat_id": target, "message_id": int(sent.id)})
        except Exception as exc:
            logger.warning("Task 3 could not publish progress in configured channel %s (%s)", target, type(exc).__name__)

    state["progress_posts"] = updated_posts
    await _save_state(state)


async def _handle_progress_message(message, state) -> bool:
    payload = parse_progress_payload(_text_of(message))
    if not payload or (payload.get("overall") is None and not payload.get("per_quality")):
        return False
    async with _PROGRESS_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") in {None, "idle", "complete"}:
            return True
        progress = dict(latest.get("progress_by_quality") or {})
        progress.update(payload.get("per_quality") or {})
        details = dict(latest.get("progress_details") or {})
        details.update({key: value for key, value in (payload.get("details") or {}).items() if value})
        latest["progress_by_quality"] = progress
        latest["progress_details"] = details
        if payload.get("overall") is not None:
            latest["overall_progress"] = payload["overall"]
        if payload.get("done") is not None:
            latest["progress_done"] = payload["done"]
        if payload.get("total") is not None:
            latest["progress_total"] = payload["total"]
        if payload.get("workload"):
            latest["progress_workload"] = payload["workload"]
        await _save_state(latest)
        await _publish_or_edit_progress(latest)
    return True


def _expected_output_item(state, filename: str):
    basename = Path(str(filename).replace("\\", "/")).name.casefold()
    stem = Path(basename).stem
    for index, item in enumerate(state.get("items") or []):
        if item.get("output_message_id") or item.get("pending_output_message_id"):
            continue
        expected = str(item.get("generated_filename") or "")
        if not expected:
            continue
        expected_name = Path(expected.replace("\\", "/")).name.casefold()
        if basename == expected_name or stem == Path(expected_name).stem.casefold():
            return index
    return None


async def _handle_output_document(client, message, state) -> bool:
    if not state or state.get("phase") != "waiting_outputs":
        return False
    filename = _media_filename(message)
    if not filename:
        return False
    index = _expected_output_item(state, filename)
    if index is None:
        logger.info("Task 3 ignored Rename Bot media that did not match a generated output filename: %s", filename)
        return True
    if int(message.id) in {int(value) for value in state.get("seen_output_message_ids", [])}:
        return True
    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") != "waiting_outputs":
            return True
        latest_items = list(latest.get("items") or [])
        if index >= len(latest_items) or latest_items[index].get("output_message_id") or latest_items[index].get("pending_output_message_id"):
            return True
        latest_items[index]["pending_output_message_id"] = int(message.id)
        latest["items"] = latest_items
        await _save_state(latest)

    try:
        await client.forward_messages(
            chat_id=int(state["source_chat_id"]),
            from_chat_id=int(state["rename_bot_id"]),
            message_ids=int(message.id),
        )
    except Exception as exc:
        async with _QUEUE_LOCK:
            latest = await _get_state()
            if latest and latest.get("phase") == "waiting_outputs":
                latest_items = list(latest.get("items") or [])
                if index < len(latest_items):
                    latest_items[index].pop("pending_output_message_id", None)
                    latest["items"] = latest_items
                    await _save_state(latest)
        logger.exception("Task 3 could not forward completed output %s (%s)", filename, type(exc).__name__)
        return True

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") != "waiting_outputs":
            return True
        latest_items = list(latest.get("items") or [])
        if index < len(latest_items) and int(latest_items[index].get("pending_output_message_id", -1)) == int(message.id):
            latest_items[index].pop("pending_output_message_id", None)
            latest_items[index]["output_message_id"] = int(message.id)
            latest_items[index]["output_filename"] = filename
            latest["items"] = latest_items
            seen = list(latest.get("seen_output_message_ids") or [])
            seen.append(int(message.id))
            latest["seen_output_message_ids"] = seen
            forwarded = list(latest.get("outputs_forwarded") or [])
            forwarded.append(filename)
            latest["outputs_forwarded"] = forwarded
            if len(forwarded) >= len(latest_items) and len(latest_items) == MAX_BATCH_FILES:
                latest["phase"] = "complete"
                latest["completed_at"] = datetime.now(timezone.utc)
                latest["completed_output_filenames"] = [item.get("generated_filename") for item in latest_items if item.get("generated_filename")]
            await _save_state(latest)
    logger.info("Task 3 forwarded completed renamed output %s to Anime File Channel", filename)
    return True


async def handle_rename_bot_message(client, message) -> None:
    """Handle the configured Rename Bot's prompts, Document button, progress and outputs."""
    try:
        settings = await _settings_collection().find_one({"_id": "primary"})
        if not settings:
            return
        rename_bot_id = settings.get("rename_bot_id")
        if not rename_bot_id:
            return
        chat_id = int(getattr(message.chat, "id", 0))
        sender_id = getattr(getattr(message, "from_user", None), "id", None)
        if chat_id != int(rename_bot_id) or sender_id != int(rename_bot_id):
            return

        state = await _get_state()
        if await _handle_rename_prompt(client, message, settings, state):
            return
        if await _handle_document_selection(client, message, state):
            return
        await _handle_progress_message(message, state)
        # Progress/status text never qualifies as an output; only a media
        # attachment with a matching generated filename is forwarded.
        await _handle_output_document(client, message, state)
    except Exception:
        logger.exception("Task 3 Rename Bot message handler failed")


def install_personal_task3_handlers(client) -> bool:
    """Install Task 3 source, Rename Bot and edited-progress handlers once."""
    if getattr(client, "_aniflix_task3_handlers_installed", False):
        return False
    from pyrogram import filters
    from pyrogram.handlers import MessageHandler, EditedMessageHandler

    client.add_handler(MessageHandler(handle_anime_file, filters.channel), group=50)
    client.add_handler(MessageHandler(handle_rename_bot_message, filters.private), group=50)
    client.add_handler(EditedMessageHandler(handle_rename_bot_message, filters.private), group=50)
    client._aniflix_task3_handlers_installed = True
    logger.info("Task 3 personal-account handlers installed")
    return True
