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
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Optional

from helper.file_names import normalize_anime_title
from helper.personal_task2 import _media_filename, _same_filename, extract_old_filename_prompt
from helper.task2_filename import parse_task2_filename
from helper.task3_batches import title_match_key

logger = logging.getLogger(__name__)

SETTINGS_COLLECTION = "anime_autopost_settings"
STATE_COLLECTION = "anime_autopost_task3_state"
PRESETS_COLLECTION = "anime_autopost_saved_batches"
STATE_ID = "primary"
QUALITY_ORDER = ("480p", "720p", "1080p")
MAX_BATCH_FILES = 3
_QUEUE_LOCK = asyncio.Lock()
_PROGRESS_LOCK = asyncio.Lock()
_DOCUMENT_RETRY_TASKS: dict[str, asyncio.Task] = {}
_CANCEL_COMMAND_RE = re.compile(r"^/canceljob(?:@\w+)?(?:\s|$)", re.IGNORECASE)
_HANDLED_CANCEL_MSG_IDS: set[int] = set()

_QUALITY_ALIASES = {
    "480p": re.compile(r"(?i)480\s*[pᴘ]"),
    "720p": re.compile(r"(?i)720\s*[pᴘ]"),
    "1080p": re.compile(r"(?i)1080\s*[pᴘ]"),
}
_PERCENT_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%")
_DONE_RE = re.compile(r"(?i)(\d+)\s*/\s*(\d+)\s*Done")
_SELECT_OUTPUT_TYPE_RE = re.compile(r"(?i)\bSelect\s+The\s+Output\s+File\s+Type\b")
_DOCUMENT_LABEL_RE = re.compile(r"(?i)(?:^|[\s\[\(\Vert{}•\-–—:]+)(?:doc\vert{}document)(?:[\s\]\)\|•\-–—:]+|$)")
_VIDEO_LABEL_RE = re.compile(r"(?i)(?:^|[\s\[\(\Vert{}•\-–—:]+)(?:vid\vert{}video)(?:[\s\]\)\|•\-–—:]+|$)")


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


def _is_canceljob_command(message) -> bool:
    text = _text_of(message).strip()
    return bool(_CANCEL_COMMAND_RE.match(text))


def _media_quality(filename: str, caption: str = "") -> str:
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
            i
            for i, line in enumerate(lines)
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
        lines.append(
            f"<b>{'1️⃣' if quality == '480p' else '2️⃣' if quality == '720p' else '3️⃣'} "
            f"{labels[quality]} [{_bar(value, 8)}] {value:.0f}%</b>"
        )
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
    document["updated_at"]
