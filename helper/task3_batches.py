"""Persistent filename presets for Task 3 batches 1-5.

This module is deliberately pure Python so preset validation and matching rules
can be tested without a Telegram or MongoDB connection.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from helper.file_names import normalize_anime_title
from helper.task2_filename import parse_task2_filename

QUALITY_ORDER = ("480p", "720p", "1080p")
_TRAILING_RELEASE_LABELS = {
    "tamil", "audio", "dub", "dubbed", "sub", "subbed", "version",
    "english", "japanese", "hindi", "telugu", "malayalam", "kannada",
    "bengali", "dual", "multi",
}


def title_match_key(title: str) -> str:
    """Normalize anime title text and remove only common trailing release labels."""
    value = normalize_anime_title(title)
    tokens = re.sub(r"[^a-z0-9]+", " ", value.casefold()).split()
    while tokens and tokens[-1] in _TRAILING_RELEASE_LABELS:
        tokens.pop()
    return " ".join(tokens)


def parse_preset_filename(filename: str) -> dict[str, str]:
    """Read the anime identity and quality encoded in a saved filename."""
    raw = str(filename or "")
    fields = parse_task2_filename(raw)
    quality = str(fields.get("quality") or "").casefold()
    if quality not in QUALITY_ORDER:
        raise ValueError("Filename must include 480p, 720p, or 1080p quality.")
    title = str(fields.get("title") or "").strip()
    key = title_match_key(title)
    if not key:
        raise ValueError("Could not identify an anime title in this filename.")
    return {
        "filename": raw,
        "quality": quality,
        "title": title,
        "title_key": key,
        "season": str(fields.get("season") or "XX"),
        "episode": str(fields.get("episode") or "XX"),
    }


def display_anime_title(title: str) -> str:
    """Remove the ANIFLIX prefix from the display title without altering casing."""
    value = str(title or "").strip()
    value = re.sub(
        r"(?i)^\s*@?aniflix(?:\s+network)?(?:\s+tamil)?\s*[-|:]+\s*",
        "",
        value,
    )
    value = re.sub(r"(?i)^\s*@?aniflixanimetamil\s*[-|:]+\s*", "", value)
    return value.strip()


def build_saved_batch_document(
    batch_number: int,
    user_id: int,
    filenames: list[str],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate three exact filenames and return the MongoDB preset document."""
    batch_number = int(batch_number)
    if batch_number not in range(1, 6):
        raise ValueError("Batch number must be between 1 and 5.")
    if len(filenames) != 3:
        raise ValueError("A batch must contain exactly three filenames.")

    parsed = [parse_preset_filename(value) for value in filenames]
    expected = list(QUALITY_ORDER)
    actual = [item["quality"] for item in parsed]
    if actual != expected:
        raise ValueError("Save filenames in this order: 480p first, 720p second, and 1080p third.")

    first = parsed[0]
    for item in parsed[1:]:
        if item["title_key"] != first["title_key"]:
            raise ValueError("All three filenames must belong to the same anime title.")
        if item["season"] != first["season"] or item["episode"] != first["episode"]:
            raise ValueError("All three filenames must belong to the same season and episode.")

    timestamp = now or datetime.now(timezone.utc)
    return {
        "_id": f"{int(user_id)}:batch{batch_number}",
        "user_id": int(user_id),
        "batch_number": batch_number,
        "title": display_anime_title(first["title"]),
        "title_key": first["title_key"],
        "season": first["season"],
        "episode": first["episode"],
        # Store the strings verbatim; do not trim, render, or sanitize filenames.
        "filenames": {item["quality"]: item["filename"] for item in parsed},
        "filename_order": [item["filename"] for item in parsed],
        "created_at": timestamp,
        "updated_at": timestamp,
    }
