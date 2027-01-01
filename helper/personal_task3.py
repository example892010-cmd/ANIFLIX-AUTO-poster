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
import uuid
from difflib import SequenceMatcher
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from helper.file_names import normalize_anime_title
from helper.personal_task2 import extract_old_filename_prompt, _media_filename, _same_filename
from helper.task2_filename import parse_task2_filename
from helper.task3_batches import title_match_key

logger = logging.getLogger(__name__)

SETTINGS_COLLECTION = "anime_autopost_settings"
STATE_COLLECTION = "anime_autopost_task3_state"
PRESETS_COLLECTION = "anime_autopost_saved_batches"
STATE_ID = "primary"
QUALITY_ORDER = ("480p", "720p", "1080p")
MAX_BATCH_FILES = 3
BATCH_RECEIVED_TEXT = "3 files received batch received"
GETLINKAUTO_COMMAND = "/getlinkauto"
_QUEUE_LOCK = asyncio.Lock()
_PROGRESS_LOCK = asyncio.Lock()
_DOCUMENT_RETRY_TASKS: dict[str, asyncio.Task] = {}

_QUALITY_ALIASES = {
    "480p": re.compile(r"(?i)480\s*[pᴘ]"),
    "720p": re.compile(r"(?i)720\s*[pᴘ]"),
    "1080p": re.compile(r"(?i)1080\s*[pᴘ]"),
}
_PERCENT_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%")
_DONE_RE = re.compile(r"(?i)(\d+)\s*/\s*(\d+)\s*Done")
_SELECT_OUTPUT_TYPE_RE = re.compile(r"(?i)\bSelect\s+The\s+Output\s+File\s+Type\b")
_DOCUMENT_LABEL_RE = re.compile(r"(?i)(?:^|[\s\[\(\|•\-–—:]+)(?:doc|document)(?:[\s\]\)\|•\-–—:]+|$)")
_VIDEO_LABEL_RE = re.compile(r"(?i)(?:^|[\s\[\(\|•\-–—:]+)(?:vid|video)(?:[\s\]\)\|•\-–—:]+|$)")


def _database():
    from helper.database import codeflixbots
    return codeflixbots.codeflixbots


def _settings_collection():
    return _database()[SETTINGS_COLLECTION]


def _state_collection():
    return _database()[STATE_COLLECTION]


def _presets_collection():
    return _database()[PRESETS_COLLECTION]


def _text_of(message) -> str:
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


def _media_quality(filename: str, caption: str = "") -> str:
    """Detect supported quality from the real filename, with caption fallback.

    Some Telegram uploads expose a generic file_name while the resolution is
    written in the caption. Accept the common spaced/Unicode-p variants too.
    """
    combined = f"{filename or ''}\n{caption or ''}"
    parsed = parse_task2_filename(filename or combined)
    quality = str(parsed.get("quality") or "").lower()
    if quality in QUALITY_ORDER:
        return quality
    for candidate in QUALITY_ORDER:
        if _QUALITY_ALIASES[candidate].search(combined):
            return candidate
    return ""


def _file_identity_from_fields(fields: dict[str, Any]) -> tuple[str, str, str]:
    return (
        normalize_anime_title(fields.get("title", "")),
        str(fields.get("season") or "XX").casefold(),
        str(fields.get("episode") or "XX").casefold(),
    )


def _file_identity(filename: str) -> tuple[str, str, str]:
    return _file_identity_from_fields(parse_task2_filename(filename))


def _same_batch_identity(left, right) -> bool:
    """Match quality variants even when one filename omits season/episode tags."""
    left_title, left_season, left_episode = (list(left) + ["", "XX", "XX"])[:3]
    right_title, right_season, right_episode = (list(right) + ["", "XX", "XX"])[:3]
    left_title = re.sub(r"[^a-z0-9]+", " ", str(left_title).casefold()).strip()
    right_title = re.sub(r"[^a-z0-9]+", " ", str(right_title).casefold()).strip()
    if left_title and right_title and left_title != right_title:
        if min(len(left_title), len(right_title)) < 8 or SequenceMatcher(None, left_title, right_title).ratio() < 0.86:
            return False
    if left_season not in (None, "", "xx") and right_season not in (None, "", "xx"):
        if str(left_season).casefold() != str(right_season).casefold():
            return False
    if left_episode not in (None, "", "xx") and right_episode not in (None, "", "xx"):
        if str(left_episode).casefold() != str(right_episode).casefold():
            return False
    return True


def _item_for_message(message) -> Optional[dict[str, Any]]:
    filename = _media_filename(message)
    if not filename:
        return None
    caption = str(getattr(message, "caption", None) or "")
    quality = _media_quality(filename, caption)
    if not quality:
        logger.info("Task 3 ignored file without a supported 480p/720p/1080p quality: %s", filename)
        return None
    fields = parse_task2_filename(filename)
    caption_fields = parse_task2_filename(caption) if caption else {}
    filename_title = str(fields.get("title") or "").strip()
    generic_stem = Path(filename).stem.casefold() in {"video", "document", "file", "telegram_file"}
    if caption_fields.get("title") and (not filename_title or generic_stem):
        fields = caption_fields
    identity = _file_identity_from_fields(fields)
    return {
        "source_message_id": int(message.id),
        "source_filename": filename,
        "quality": quality,
        "title": fields.get("title") or Path(filename).stem,
        "season": fields.get("season") or "XX",
        "episode": fields.get("episode") or "XX",
        "batch_identity": identity,
        "parsed_fields": fields,
        "generated_filename": None,
        "document_selected": False,
        "output_message_id": None,
        "forwarded_to_source": False,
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
    document.pop("_id", None)
    document["updated_at"] = datetime.now(timezone.utc)
    await _state_collection().update_one(
        {"_id": STATE_ID}, {"$set": document}, upsert=True
    )


async def _notify_three_files_batch_received(client, task_id: str, source_chat_id: int) -> None:
    """Send '3 files received batch received' once to the Anime File Channel."""
    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("task_id") != task_id or latest.get("phase") == "cancelled":
            return
        if len(latest.get("items") or []) < MAX_BATCH_FILES:
            return
        if latest.get("batch_received_notified") or latest.get("batch_received_notifying"):
            return
        latest["batch_received_notifying"] = True
        await _save_state(latest)

    try:
        await client.send_message(int(source_chat_id), BATCH_RECEIVED_TEXT)
    except Exception:
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current and current.get("task_id") == task_id:
                current["batch_received_notifying"] = False
                await _save_state(current)
        logger.exception("Task 3 could not send '%s' to channel %s", BATCH_RECEIVED_TEXT, source_chat_id)
        return

    async with _QUEUE_LOCK:
        current = await _get_state()
        if current and current.get("task_id") == task_id:
            current["batch_received_notifying"] = False
            current["batch_received_notified"] = True
            current["batch_received_notified_at"] = datetime.now(timezone.utc)
            await _save_state(current)
    logger.info("Task 3 sent '%s' to channel %s", BATCH_RECEIVED_TEXT, source_chat_id)


async def _send_channel_getlinkauto_once(client, task_id: str, source_chat_id: int) -> None:
    """Send /getlinkauto once to the Anime File Channel after all 3 renamed files are forwarded."""
    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("task_id") != task_id or latest.get("phase") == "cancelled":
            return
        items = list(latest.get("items") or [])
        if len(items) < MAX_BATCH_FILES or not all(bool(entry.get("forwarded_to_source")) for entry in items[:MAX_BATCH_FILES]):
            return
        if latest.get("post_outputs_getlinkauto_sent") or latest.get("post_outputs_getlinkauto_sending"):
            return
        latest["post_outputs_getlinkauto_sending"] = True
        await _save_state(latest)

    try:
        sent_cmd = await client.send_message(int(source_chat_id), GETLINKAUTO_COMMAND)
    except Exception:
        async with _QUEUE_LOCK:
            current = await _get_state()
            if current and current.get("task_id") == task_id:
                current["post_outputs_getlinkauto_sending"] = False
                await _save_state(current)
        logger.exception("Task 3 could not send %s to channel %s after 3 renamed files", GETLINKAUTO_COMMAND, source_chat_id)
        return

    async with _QUEUE_LOCK:
        current = await _get_state()
        if current and current.get("task_id") == task_id:
            current["post_outputs_getlinkauto_sending"] = False
            current["post_outputs_getlinkauto_sent"] = True
            current["post_outputs_getlinkauto_message_id"] = int(getattr(sent_cmd, "id", 0) or 0)
            current["post_outputs_getlinkauto_sent_at"] = datetime.now(timezone.utc)
            await _save_state(current)
    logger.info("Task 3 sent %s to channel %s after all 3 renamed files were forwarded", GETLINKAUTO_COMMAND, source_chat_id)


async def _forward_source_item(client, state: dict[str, Any], index: int) -> bool:
    """Forward one source file and commit the phase only if this task is still active."""
    items = state.get("items") or []
    if index < 0 or index >= len(items):
        return False
    task_id = state.get("task_id")
    latest = await _get_state()
    if not latest or latest.get("task_id") != task_id or latest.get("phase") != "sending_file":
        logger.info("Task 3 skipped forwarding because the active task changed or was cancelled")
        return False
    item = items[index]
    try:
        await client.forward_messages(
            chat_id=int(state["rename_bot_id"]),
            from_chat_id=int(state["source_chat_id"]),
            message_ids=int(item["source_message_id"]),
        )
    except Exception as exc:
        latest = await _get_state()
        if latest and latest.get("task_id") == task_id and latest.get("phase") != "cancelled":
            latest["phase"] = "forward_failed"
            latest["last_error"] = type(exc).__name__
            await _save_state(latest)
        logger.exception("Task 3 could not forward source file %s", item.get("source_message_id"))
        return False

    latest = await _get_state()
    if not latest or latest.get("task_id") != task_id or latest.get("phase") == "cancelled":
        logger.info("Task 3 was cancelled while a source-file forward was in progress")
        return False
    latest["phase"] = "awaiting_prompt"
    latest["current_index"] = index
    latest_items = list(latest.get("items") or [])
    if index >= len(latest_items):
        return False
    latest_items[index]["forwarded_at"] = datetime.now(timezone.utc)
    latest["items"] = latest_items
    await _save_state(latest)
    logger.info("Task 3 forwarded file %s/%s to Rename Bot", index + 1, len(latest_items))

    await _publish_or_edit_progress(latest, client)
    return True


async def handle_anime_file(client, message) -> None:
    """Find a saved anime preset, then queue quality-matched files sequentially."""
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

        preset = await _find_matching_saved_batch(item)
        if not preset:
            logger.info(
                "Task 3 found no unique saved batch preset for source file %s; leaving it to Task 2",
                item.get("source_filename"),
            )
            return
        quality_filename = str((preset.get("filenames") or {}).get(item["quality"]) or "")
        if not quality_filename:
            logger.error(
                "Task 3 Batch %s has no saved %s filename; source file was not forwarded",
                preset.get("batch_number"), item["quality"],
            )
            return
        item["generated_filename"] = quality_filename
        item["saved_batch_id"] = str(preset.get("_id") or "")
        item["batch_number"] = int(preset.get("batch_number", 0) or 0)
        item["title"] = str(preset.get("title") or item.get("title") or "Anime")
        item["season"] = str(preset.get("season") or item.get("season") or "XX")
        item["episode"] = str(preset.get("episode") or item.get("episode") or "XX")
        item["batch_identity"] = [
            str(preset.get("title_key") or title_match_key(item["title"])),
            item["season"],
            item["episode"],
        ]

        dispatch = None
        reached_three_files = False
        active_task_id = ""
        async with _QUEUE_LOCK:
            state = await _get_state()
            phase = (state or {}).get("phase")
            if state and phase not in {None, "complete", "idle", "cancelled"}:
                if str(state.get("saved_batch_id") or "") != str(preset.get("_id") or ""):
                    logger.warning(
                        "Task 3 ignored source file from Batch %s while Batch %s is active",
                        preset.get("batch_number"), state.get("batch_number"),
                    )
                    return
            if state and phase == "complete":
                completed_names = {str(value).casefold() for value in state.get("completed_output_filenames", [])}
                if item["source_filename"].casefold() in completed_names:
                    return

            if not state or phase in {None, "complete", "idle", "cancelled"}:
                state = {
                    "_id": STATE_ID,
                    "task_id": uuid.uuid4().hex,
                    "phase": "sending_file",
                    "source_chat_id": int(source_chat_id),
                    "rename_bot_id": int(rename_bot_id),
                    "saved_batch_id": str(preset.get("_id") or ""),
                    "batch_number": int(preset.get("batch_number", 0) or 0),
                    "saved_batch_title": str(preset.get("title") or item.get("title") or "Anime"),
                    "items": [item],
                    "current_index": 0,
                    "selected_count": 0,
                    "outputs_forwarded": [],
                    "seen_output_message_ids": [],
                    "progress_by_quality": {},
                    "progress_details": {},
                    "progress_posts": [],
                    "batch_received_notified": False,
                    "batch_received_notifying": False,
                    "post_outputs_getlinkauto_sent": False,
                    "post_outputs_getlinkauto_sending": False,
                    "started_at": datetime.now(timezone.utc),
                    "batch_identity": list(item["batch_identity"]),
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
                if not _same_batch_identity(
                    items[0].get("batch_identity") or _file_identity(items[0]["source_filename"]),
                    item.get("batch_identity") or _file_identity(item["source_filename"]),
                ):
                    logger.warning(
                        "Task 3 ignored file %s because its anime/episode identity does not match the active batch: first=%s incoming=%s",
                        item["source_filename"], state.get("batch_identity"), _file_identity(item["source_filename"]),
                    )
                    return
                if any(existing.get("quality") == item["quality"] for existing in items):
                    logger.info("Task 3 ignored a duplicate %s source quality", item["quality"])
                    return
                items.append(item)
                state["items"] = items
                if len(items) == MAX_BATCH_FILES and not state.get("batch_received_notified") and not state.get("batch_received_notifying"):
                    reached_three_files = True
                    active_task_id = str(state.get("task_id") or "")
                if phase == "awaiting_more_files":
                    dispatch = len(items) - 1
                    state["current_index"] = dispatch
                    state["phase"] = "sending_file"
                await _save_state(state)

        if reached_three_files and active_task_id:
            await _notify_three_files_batch_received(client, active_task_id, int(source_chat_id))
        if dispatch is not None:
            await _forward_source_item(client, state, dispatch)
    except Exception:
        logger.exception("Task 3 source-channel handler failed")


async def _handle_rename_prompt(client, message, settings, state) -> bool:
    original_filename = extract_old_filename_prompt(_text_of(message))
    if not original_filename:
        return False
    if not state or state.get("phase") != "awaiting_prompt":
        return False

    index = int(state.get("current_index", 0))
    items = list(state.get("items") or [])
    if index >= len(items):
        return True
    expected = str(items[index].get("source_filename") or "")
    if expected and not expected.startswith("telegram_file_") and not _same_filename(expected, original_filename):
        logger.warning("Task 3 ignored prompt whose old filename does not match the active source file")
        return True

    new_filename = str(items[index].get("generated_filename") or "")
    if not new_filename:
        logger.error("Task 3 has no exact saved filename for the active source quality")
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
    latest = await _get_state()
    if latest and latest.get("phase") == "awaiting_document":
        await _publish_or_edit_progress(latest, client)
    return True


def _is_document_button_label(raw_label: str) -> bool:
    label = str(raw_label or "").strip()
    if not label:
        return False
    if _VIDEO_LABEL_RE.search(label):
        return False
    return bool(_DOCUMENT_LABEL_RE.search(label) or label.casefold() in {"document", "doc", "📄 document", "📁 document"})


def _first_inline_button_position(message) -> Optional[tuple[int, int]]:
    """Return (0, 0) when the message has at least one inline button."""
    markup = getattr(message, "reply_markup", None)
    inline_rows = getattr(markup, "inline_keyboard", None) or []
    if inline_rows and len(inline_rows[0]) > 0:
        return 0, 0
    return None


def _document_button_position(message) -> Optional[tuple[int, int]]:
    """Find a Document button in inline or reply keyboards, never selecting Video."""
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
    """Send /getlinkauto once to the Anime File Channel after the first Document click."""
    latest = await _get_state()
    if not latest or latest.get("task_id") != state.get("task_id"):
        return state
    if latest.get("getlinkauto_attempted") or latest.get("getlinkauto_sent"):
        return latest

    latest["getlinkauto_attempted"] = True
    latest["getlinkauto_attempted_at"] = datetime.now(timezone.utc)
    await _save_state(latest)
    try:
        command_message = await client.send_message(int(latest["source_chat_id"]), GETLINKAUTO_COMMAND)
    except Exception as exc:
        latest["getlinkauto_failed"] = True
        latest["getlinkauto_error"] = type(exc).__name__
        await _save_state(latest)
        logger.exception("Task 3 one-time %s send failed after first Document selection", GETLINKAUTO_COMMAND)
        return latest

    latest["getlinkauto_sent"] = True
    latest["getlinkauto_message_id"] = int(getattr(command_message, "id", 0) or 0)
    latest["getlinkauto_sent_at"] = datetime.now(timezone.utc)
    await _save_state(latest)
    logger.info("Task 3 sent %s once after the first Document selection", GETLINKAUTO_COMMAND)
    return latest


async def _finish_document_selection(client, state, index: int) -> None:
    items = list(state.get("items") or [])
    if index >= len(items):
        return
    items[index]["document_selected"] = True
    items[index]["document_selected_at"] = datetime.now(timezone.utc)
    state["items"] = items
    state["selected_count"] = sum(1 for item in items if item.get("document_selected"))
    await _save_state(state)

    if state["selected_count"] == 1:
        state = await _send_getlinkauto_once(client, state)
        if not state.get("getlinkauto_sent"):
            state["phase"] = "getlinkauto_failed"
            state["last_error"] = "getlinkauto_send_failed"
            await _save_state(state)
            logger.error("Task 3 paused because %s was not confirmed as sent", GETLINKAUTO_COMMAND)
            return
        items = list(state.get("items") or [])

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
        logger.info(
            "Task 3 selected Document for %s file(s); waiting for the next source upload (getlinkauto_attempted=%s)",
            state["selected_count"], bool(state.get("getlinkauto_attempted")),
        )
        return

    state["phase"] = "waiting_outputs"
    await _save_state(state)
    logger.info("Task 3 completed all three Document selections; waiting for output documents")


async def _retry_document_selection_loop(client, task_id: str, index: int, chat_id: int, message_id: int) -> None:
    """Safely poll for the target button when the Rename Bot displays it late."""
    try:
        for _attempt in range(6):
            await asyncio.sleep(2.0)
            async with _QUEUE_LOCK:
                latest = await _get_state()
                if (
                    not latest
                    or latest.get("task_id") != task_id
                    or latest.get("phase") not in {"awaiting_document", "document_selection_failed"}
                    or int(latest.get("current_index", -1)) != index
                ):
                    return
            try:
                refreshed = await client.get_messages(chat_id, message_id)
            except Exception:
                refreshed = None
            if isinstance(refreshed, (list, tuple)):
                refreshed = refreshed[0] if refreshed else None
            if refreshed is None:
                continue
            position = _target_button_position(refreshed)
            if position is None:
                continue
            async with _QUEUE_LOCK:
                latest = await _get_state()
                if (
                    not latest
                    or latest.get("task_id") != task_id
                    or latest.get("phase") not in {"awaiting_document", "document_selection_failed"}
                    or int(latest.get("current_index", -1)) != index
                ):
                    return
                latest["phase"] = "selecting_document"
                latest["selection_message_id"] = int(message_id)
                await _save_state(latest)
            try:
                await refreshed.click(position[0], position[1], timeout=20)
            except Exception as exc:
                async with _QUEUE_LOCK:
                    latest = await _get_state()
                    if latest and latest.get("task_id") == task_id and latest.get("phase") == "selecting_document":
                        latest["phase"] = "awaiting_document"
                        latest["last_error"] = type(exc).__name__
                        await _save_state(latest)
                logger.warning("Task 3 Document click retry failed (%s); will keep waiting", type(exc).__name__)
                continue

            async with _QUEUE_LOCK:
                latest = await _get_state()
                if latest and latest.get("task_id") == task_id and latest.get("phase") == "selecting_document":
                    await _finish_document_selection(client, latest, index)
            return
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("Task 3 Document button retry loop failed")
    finally:
        _DOCUMENT_RETRY_TASKS.pop(task_id, None)


def _schedule_document_retry(client, state: dict[str, Any], index: int, message) -> None:
    task_id = str(state.get("task_id") or "")
    if not task_id:
        return
    existing = _DOCUMENT_RETRY_TASKS.get(task_id)
    if existing and not existing.done():
        return
    chat_id = int(getattr(getattr(message, "chat", None), "id", 0) or state.get("rename_bot_id") or 0)
    message_id = int(getattr(message, "id", 0) or 0)
    if not chat_id or not message_id:
        return
    _DOCUMENT_RETRY_TASKS[task_id] = asyncio.create_task(
        _retry_document_selection_loop(client, task_id, index, chat_id, message_id)
    )


async def _handle_document_selection(client, message, state) -> bool:
    async with _QUEUE_LOCK:
        latest = await _get_state()
    if not latest or latest.get("phase") not in {"awaiting_document", "document_selection_failed"}:
        return False

    index = int(latest.get("current_index", 0))
    position = _target_button_position(message)
    if position is None:
        if getattr(message, "reply_markup", None) is not None or int(getattr(message, "id", 0) or 0) > 0:
            _schedule_document_retry(client, latest, index, message)
        return False

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if (
            not latest
            or latest.get("phase") not in {"awaiting_document", "document_selection_failed"}
            or int(latest.get("current_index", -1)) != index
        ):
            return True
        latest["phase"] = "selecting_document"
        latest["selection_message_id"] = int(message.id)
        await _save_state(latest)

    try:
        await message.click(position[0], position[1], timeout=20)
    except Exception as exc:
        async with _QUEUE_LOCK:
            latest = await _get_state()
            if latest and latest.get("phase") == "selecting_document" and int(latest.get("selection_message_id", -1)) == int(message.id):
                latest["phase"] = "awaiting_document"
                latest["last_error"] = type(exc).__name__
                await _save_state(latest)
        _schedule_document_retry(client, latest or state, index, message)
        logger.warning("Task 3 could not click Document on Rename Bot message %s (%s); retrying", message.id, type(exc).__name__)
        return True

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") != "selecting_document" or int(latest.get("selection_message_id", -1)) != int(message.id):
            return True
        await _finish_document_selection(client, latest, index)
    return True


def _route_match_title(value: str) -> str:
    """Normalize trailing language/release labels while retaining the anime title."""
    tokens = re.sub(r"[^a-z0-9]+", " ", normalize_anime_title(value)).split()
    trailing_noise = {
        "official", "tamil", "audio", "dub", "dubbed", "sub", "subbed",
        "version", "eng", "english", "japanese", "dual", "multi",
        "uncensored", "hindi", "telugu", "malayalam", "kannada", "bengali",
        "jpn", "hd", "sd", "fhd", "hdrip", "hdtv", "webrip", "web",
        "dl", "bluray", "brrip", "x264", "x265", "hevc", "av1",
    }
    while tokens and tokens[-1] in trailing_noise:
        tokens.pop()
    return " ".join(tokens)


def _route_titles_match(left: str, right: str) -> bool:
    a = _route_match_title(left)
    b = _route_match_title(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 10:
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.92


async def _find_matching_saved_batch(item: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Find one unambiguous saved preset by anime title and episode identity."""
    fields = item.get("parsed_fields") or parse_task2_filename(item.get("source_filename") or "")
    incoming_title = str(fields.get("title") or item.get("title") or "")
    incoming_key = title_match_key(incoming_title)
    if not incoming_key:
        return None

    incoming_season = str(fields.get("season") or item.get("season") or "XX")
    incoming_episode = str(fields.get("episode") or item.get("episode") or "XX")
    matches: list[dict[str, Any]] = []
    cursor = _presets_collection().find({})
    if hasattr(cursor, "limit"):
        cursor = cursor.limit(100)
    async for preset in cursor:
        saved_title = str(preset.get("title_key") or title_match_key(preset.get("title") or ""))
        if not saved_title or not _route_titles_match(incoming_key, saved_title):
            continue

        saved_season = str(preset.get("season") or "XX")
        saved_episode = str(preset.get("episode") or "XX")
        if incoming_season != "XX" and saved_season != "XX" and incoming_season != saved_season:
            continue
        if incoming_episode != "XX" and saved_episode != "XX" and incoming_episode != saved_episode:
            continue
        filenames = preset.get("filenames") or {}
        if not all(str(filenames.get(quality) or "") for quality in QUALITY_ORDER):
            logger.warning("Task 3 ignored incomplete saved Batch %s preset", preset.get("batch_number"))
            continue
        matches.append(preset)

    if len(matches) != 1:
        if len(matches) > 1:
            logger.error(
                "Task 3 found multiple saved batch presets for %r S%s EP%s; refusing to guess",
                incoming_title, incoming_season, incoming_episode,
            )
        return None
    return matches[0]


async def has_active_task() -> bool:
    """Whether Task 3 currently owns the Rename Bot workflow."""
    state = await _get_state()
    return bool(state and state.get("phase") not in {None, "idle", "complete", "cancelled"})


def _as_chat_target(value):
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return value


async def _progress_targets(state) -> list[Any]:
    """Return every configured global ongoing destination plus this anime's channel."""
    database = _database()
    first = (state.get("items") or [{}])[0]
    title = str(first.get("title") or "").strip()
    title_key = normalize_anime_title(title)
    routes = database["anime_routes"]
    route = await routes.find_one({"title_key": title_key}) if title_key else None
    if route is None and title:
        route = await routes.find_one({
            "title": {"$regex": "^" + re.escape(title) + "$", "$options": "i"}
        })
    if route is None and title:
        try:
            cursor = routes.find({})
        except (AttributeError, TypeError):
            cursor = None
        if cursor is not None:
            if hasattr(cursor, "limit"):
                cursor = cursor.limit(1000)
            async for candidate in cursor:
                saved_title = str(candidate.get("title") or candidate.get("title_key") or "")
                if _route_titles_match(title, saved_title):
                    route = candidate
                    logger.info("Task 3 matched anime route %r to incoming title %r", saved_title, title)
                    break

    targets: list[Any] = []
    global_doc = await database["ongoing_channel_settings"].find_one({"_id": "global"}) or {}
    for channel in global_doc.get("channels") or []:
        if not isinstance(channel, dict) or channel.get("active", True) is False:
            continue
        target = channel.get("chat_id", channel.get("target"))
        if target is not None and str(target).strip():
            targets.append(_as_chat_target(target))

    if route:
        individual = route.get("individual_channel")
        if individual is not None and str(individual).strip():
            targets.append(_as_chat_target(individual))
        ongoing = route.get("ongoing_channels") or (
            [route.get("ongoing_channel")] if route.get("ongoing_channel") else []
        )
        targets.extend(_as_chat_target(value) for value in ongoing if value is not None)

    unique: list[Any] = []
    seen = set()
    for target in targets:
        key = str(target).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(target)
    logger.info(
        "Task 3 progress destinations for %r: %s",
        title,
        ", ".join(map(str, unique)) if unique else "none configured",
    )
    return unique


async def _publish_or_edit_progress(state, personal_client=None) -> None:
    """Publish once per configured destination, then edit those same messages."""
    current_state = await _get_state()
    if not current_state or current_state.get("task_id") != state.get("task_id") or current_state.get("phase") == "cancelled":
        logger.debug("Task 3 skipped a progress publication because the task is no longer active")
        return
    state = current_state
    bot_client = getattr(personal_client, "_aniflix_bot_client", None) if personal_client else None
    if bot_client is None:
        try:
            from helper.personal_account import personal_account_manager
            bot_client = getattr(personal_account_manager, "bot_client", None)
            if bot_client is None:
                linked_personal = getattr(personal_account_manager, "client", None)
                bot_client = getattr(linked_personal, "_aniflix_bot_client", None)
        except Exception:
            bot_client = None
    if bot_client is None or not getattr(bot_client, "is_connected", True):
        logger.error(
            "Task 3 cannot publish progress: main ANIFLIX bot client is unavailable (client=%s)",
            "missing" if bot_client is None else "disconnected",
        )
        return

    targets = await _progress_targets(state)
    if not targets:
        logger.warning("Task 3 has no configured channel destinations for progress publication")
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
                    logger.debug("Task 3 edited progress post in %s", target)
                    continue
                except Exception as edit_error:
                    if "MESSAGE_NOT_MODIFIED" in str(edit_error).upper():
                        continue
                    logger.warning(
                        "Task 3 edit failed in %s (%s: %s); sending a replacement",
                        target, type(edit_error).__name__, str(edit_error)[:240],
                    )
            sent = await bot_client.send_message(
                chat_id=target,
                text=text,
                parse_mode="html",
                disable_web_page_preview=True,
            )
            replacement = {"chat_id": target, "message_id": int(sent.id)}
            updated_posts = [item for item in updated_posts if str(item.get("chat_id")) != key]
            updated_posts.append(replacement)
            logger.info("Task 3 progress post published in channel %s (message %s)", target, sent.id)
        except Exception as exc:
            logger.exception(
                "Task 3 could not publish progress in configured channel %s (%s: %s)",
                target, type(exc).__name__, str(exc)[:240],
            )

    state["progress_posts"] = updated_posts
    await _save_state(state)


async def _handle_progress_message(client, message, state) -> bool:
    raw_text = _text_of(message)
    payload = parse_progress_payload(raw_text)
    if not payload or (payload.get("overall") is None and not payload.get("per_quality")):
        if "%" in raw_text:
            logger.warning(
                "Task 3 received a Rename Bot message with percentages but could not parse its progress layout: %s",
                raw_text[:500].replace("\n", " | "),
            )
        return False
    logger.info(
        "Task 3 received Rename Bot progress: overall=%s, per_quality=%s",
        payload.get("overall"), payload.get("per_quality"),
    )
    async with _PROGRESS_LOCK:
        async with _QUEUE_LOCK:
            latest = await _get_state()
            if not latest or latest.get("phase") in {None, "idle", "complete", "cancelled"}:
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
        current = await _get_state()
        if current and current.get("task_id") == latest.get("task_id") and current.get("phase") != "cancelled":
            await _publish_or_edit_progress(current, client)
    return True


async def cancel_current_task(bot_client=None) -> dict[str, Any]:
    """Cancel the active Task 3 state and prevent any later handler from resuming it."""
    for task_id, retry_task in list(_DOCUMENT_RETRY_TASKS.items()):
        if retry_task and not retry_task.done():
            retry_task.cancel()
        _DOCUMENT_RETRY_TASKS.pop(task_id, None)

    async with _PROGRESS_LOCK:
        async with _QUEUE_LOCK:
            state = await _get_state()
            if not state or state.get("phase") in {None, "idle", "complete", "cancelled"}:
                return {"cancelled": False, "reason": "no_active_task"}
            title = str((state.get("items") or [{}])[0].get("title") or "Anime")
            posts = list(state.get("progress_posts") or [])
            state["phase"] = "cancelled"
            state["cancelled_at"] = datetime.now(timezone.utc)
            state["cancelled_title"] = title
            state["progress_posts"] = []
            state["last_error"] = "cancelled_by_admin"
            await _save_state(state)

    if bot_client is not None:
        cancel_text = (
            "🛑 <b>Anime Post Task Cancelled</b>\n\n"
            f"▸ <b>{html.escape(title)}</b>\n"
            "This task was stopped by an administrator."
        )
        for post in posts:
            try:
                await bot_client.edit_message_text(
                    chat_id=_as_chat_target(post.get("chat_id")),
                    message_id=int(post["message_id"]),
                    text=cancel_text,
                    parse_mode="html",
                    disable_web_page_preview=True,
                )
            except Exception as exc:
                logger.warning(
                    "Task 3 cancellation could not update progress post %s in %s (%s)",
                    post.get("message_id"), post.get("chat_id"), type(exc).__name__,
                )
    logger.info("Task 3 cancelled active task %r", title)
    return {"cancelled": True, "title": title, "progress_posts": len(posts)}


def _expected_output_item(state, filename: str):
    """Return the item slot for an exact expected output filename."""
    basename = Path(str(filename).replace("\\", "/")).name.casefold()
    for index, item in enumerate(state.get("items") or []):
        expected = str(item.get("generated_filename") or "")
        if not expected:
            continue
        expected_name = Path(expected.replace("\\", "/")).name.casefold()
        if basename == expected_name:
            return index
    return None


async def _forward_single_output_locked(client, state: dict[str, Any], index: int, message_id: int) -> bool:
    """Forward one completed output document once and mark it forwarded."""
    items = list(state.get("items") or [])
    if index < 0 or index >= len(items):
        return False
    item = items[index]
    if item.get("forwarded_to_source"):
        return True

    task_id = state.get("task_id")
    source_chat_id = int(state["source_chat_id"])
    rename_bot_id = int(state["rename_bot_id"])

    try:
        await client.forward_messages(
            chat_id=source_chat_id,
            from_chat_id=rename_bot_id,
            message_ids=int(message_id),
        )
    except Exception as exc:
        latest = await _get_state()
        if latest and latest.get("task_id") == task_id and latest.get("phase") != "cancelled":
            latest["last_error"] = type(exc).__name__
            latest["failed_output_filename"] = item.get("generated_filename")
            await _save_state(latest)
        logger.exception("Task 3 could not forward renamed output %s", item.get("generated_filename"))
        return False

    latest = await _get_state()
    if not latest or latest.get("task_id") != task_id or latest.get("phase") == "cancelled":
        return False
    latest_items = list(latest.get("items") or [])
    if index >= len(latest_items):
        return False
    latest_items[index]["output_message_id"] = int(message_id)
    latest_items[index]["forwarded_to_source"] = True
    latest_items[index]["forwarded_to_source_at"] = datetime.now(timezone.utc)
    latest["items"] = latest_items

    forwarded = list(latest.get("outputs_forwarded") or [])
    name = str(item.get("generated_filename") or "")
    if name:
        forwarded.append(name)
    latest["outputs_forwarded"] = forwarded

    all_forwarded = (
        len(latest_items) >= MAX_BATCH_FILES
        and all(bool(entry.get("forwarded_to_source")) for entry in latest_items[:MAX_BATCH_FILES])
        and latest.get("phase") in {"waiting_outputs", "awaiting_more_files", "awaiting_document", "sending_file", "awaiting_prompt"}
    )
    if all_forwarded:
        latest["phase"] = "complete"
        latest["completed_at"] = datetime.now(timezone.utc)
        latest["completed_output_filenames"] = [entry.get("generated_filename") for entry in latest_items]

    await _save_state(latest)
    logger.info("Task 3 forwarded renamed document %s to channel %s", name, source_chat_id)
    return all_forwarded


async def _handle_output_document(client, message, _stale_state) -> bool:
    media_document = getattr(message, "document", None)
    if media_document is None:
        return False
    filename = getattr(media_document, "file_name", None)
    if not filename:
        return False
    filename = Path(str(filename).replace("\\", "/")).name
    msg_id = int(getattr(message, "id", 0) or 0)
    if msg_id <= 0:
        return False

    completed_three_outputs = False
    task_id = ""
    source_chat_id = 0

    async with _QUEUE_LOCK:
        latest = await _get_state()
        if not latest or latest.get("phase") in {None, "idle", "cancelled"}:
            return False

        task_id = str(latest.get("task_id") or "")
        source_chat_id = int(latest.get("source_chat_id") or 0)
        seen_ids = {int(value) for value in (latest.get("seen_output_message_ids") or [])}
        if msg_id in seen_ids:
            return True

        index = _expected_output_item(latest, filename)
        if index is None:
            logger.info("Task 3 ignored Rename Bot document not matching a saved output filename: %s", filename)
            return False

        latest_items = list(latest.get("items") or [])
        if index >= len(latest_items):
            return True

        already_forwarded = bool(latest_items[index].get("forwarded_to_source"))
        seen_list = list(latest.get("seen_output_message_ids") or [])
        seen_list.append(msg_id)
        latest["seen_output_message_ids"] = seen_list

        if already_forwarded:
            await _save_state(latest)
            logger.info("Task 3 ignored duplicate output document %s (message %s)", filename, msg_id)
            return True

        latest_items[index]["output_message_id"] = msg_id
        latest_items[index]["output_filename"] = filename
        latest_items[index]["output_received_at"] = datetime.now(timezone.utc)
        latest["items"] = latest_items
        await _save_state(latest)

        completed_three_outputs = await _forward_single_output_locked(client, latest, index, msg_id)

    if completed_three_outputs and task_id and source_chat_id:
        await _send_channel_getlinkauto_once(client, task_id, source_chat_id)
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
        handled_progress = await _handle_progress_message(client, message, state)
        if not handled_progress and ("progress" in _text_of(message).casefold() or "%" in _text_of(message)):
            logger.debug("Task 3 ignored non-matching Rename Bot status message %s", message.id)
        await _handle_output_document(client, message, state)
    except Exception:
        logger.exception("Task 3 Rename Bot message handler failed")


def install_personal_task3_handlers(client) -> bool:
    """Install Task 3 source, Rename Bot and edited-progress handlers once."""
    if getattr(client, "_aniflix_task3_handlers_installed", False):
        return False
    from pyrogram import filters
    from pyrogram.handlers import MessageHandler, EditedMessageHandler

    client.add_handler(MessageHandler(handle_anime_file, filters.channel), group=49)
    client.add_handler(MessageHandler(handle_rename_bot_message, filters.private), group=49)
    client.add_handler(EditedMessageHandler(handle_rename_bot_message, filters.private), group=49)
    client._aniflix_task3_handlers_installed = True
    logger.info("Task 3 personal-account handlers installed")
    return True
