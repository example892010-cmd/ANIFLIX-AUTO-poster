"""Filename parsing and rendering for the Task 2 Rename Bot hand-off.

This module is intentionally pure Python so its parsing rules can be tested
without a Telegram connection or MongoDB.
"""
from __future__ import annotations

import re
from pathlib import Path

from helper.file_names import sanitize_filename, source_basename

_FIELD_RE = re.compile(r"\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}")
_SEASON_EPISODE_PATTERNS = (
    re.compile(
        r"(?i)(?<![A-Za-z0-9])S(?:eason)?[ ._-]*(\d{1,2})[ ._-]*E(?:P|pisode)?[ ._-]*(\d{1,6})(?:\s*[-–]\s*(\d{1,6}))?(?![A-Za-z0-9])"
    ),
    re.compile(
        r"(?i)(?<![A-Za-z0-9])Season[ ._-]*(\d{1,2})[ ._-]*Episode[ ._-]*(\d{1,6})(?:\s*[-–]\s*(\d{1,6}))?(?![A-Za-z0-9])"
    ),
)
_EPISODE_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:Episode|EP|E)[ ._-]*(\d{1,6})(?:\s*[-–]\s*(\d{1,6}))?(?![A-Za-z0-9])"
)
_QUALITY_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9])(2160p|1440p|1080p|720p|480p|360p|240p|8k|4k|2k|"
    r"WEB[- .]?DL|WEBRip|BluRay|BRRip|HDRip|HDTV)(?![A-Za-z0-9])"
)
_CODEC_PATTERN = re.compile(r"(?i)\b(x264|x265|h264|h265|hevc|av1)\b")
_AUDIO_PATTERN = re.compile(
    r"(?i)\b(dual[ ._-]*audio|multi[ ._-]*audio|tamil|japanese|english|hindi|telugu|malayalam)\b"
)
_SUBTITLE_PATTERN = re.compile(r"(?i)\b(eng(?:lish)?[ ._-]*subs?|subbed|multi[ ._-]*subs?)\b")
_SPECIAL_PATTERN = re.compile(r"(?i)\b(OVA|ONA|Special|Movie|NCOP|NCED)\b")
_WHITESPACE = re.compile(r"\s+")


def _clean_part(value: str) -> str:
    value = re.sub(r"[._]+", " ", value)
    value = re.sub(r"\s+[-–—]+\s+", " ", value)
    value = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", value)
    value = _WHITESPACE.sub(" ", value)
    return value.strip(" ._-[]()")


def parse_task2_filename(filename: str) -> dict[str, str]:
    """Extract supported Rename Bot fields from a source filename."""
    original = source_basename(filename)
    stem = Path(original).stem
    season = ""
    episode = ""
    episode_end = ""
    episode_match = None

    for pattern in _SEASON_EPISODE_PATTERNS:
        episode_match = pattern.search(stem)
        if episode_match:
            season = episode_match.group(1)
            episode = episode_match.group(2)
            episode_end = episode_match.group(3) or ""
            break
    if not episode_match:
        episode_match = _EPISODE_PATTERN.search(stem)
        if episode_match:
            episode = episode_match.group(1)
            episode_end = episode_match.group(2) or ""

    quality_match = _QUALITY_PATTERN.search(stem)
    codec_match = _CODEC_PATTERN.search(stem)
    # A language word can legitimately be part of an anime title (for example,
    # "Naruto Shippuden Tamil"). Prefer an audio tag that appears after the
    # episode marker; never strip a title word merely because it matches a
    # language name. If there is no episode marker, only treat a language token
    # after the quality marker as release metadata.
    audio_matches = list(_AUDIO_PATTERN.finditer(stem))
    audio_match = None
    if episode_match:
        audio_match = next(
            (match for match in audio_matches if match.start() >= episode_match.end()),
            None,
        )
    elif quality_match:
        audio_match = next(
            (match for match in audio_matches if match.start() >= quality_match.end()),
            None,
        )
    subtitle_match = _SUBTITLE_PATTERN.search(stem)
    special_match = _SPECIAL_PATTERN.search(stem)

    # In common release names, the title and episode precede the quality tag;
    # text following the quality tag is usually the release group.
    quality_end = quality_match.end() if quality_match else len(stem)
    if quality_match:
        title_source = stem[:quality_match.start()]
        group_source = stem[quality_end:]
    else:
        title_source = stem
        group_source = ""

    if episode_match:
        if episode_match.start() < len(title_source):
            title_source = (
                title_source[:episode_match.start()]
                + " "
                + title_source[episode_match.end():]
            )
        elif episode_match.start() >= quality_end:
            rel_start = episode_match.start() - quality_end
            rel_end = episode_match.end() - quality_end
            group_source = group_source[:rel_start] + " " + group_source[rel_end:]

    # Remove known ancillary tags in case they occur before the quality token.
    for match in (codec_match, audio_match, subtitle_match, special_match):
        if not match or match.start() >= len(title_source):
            continue
        # Bracketed release tags are removed by _clean_part below. Avoid a
        # global string replacement here because the same word may be part of
        # the anime title (e.g. "Naruto Shippuden Tamil [Tamil]").
        before = stem[match.start() - 1] if match.start() > 0 else ""
        after_index = match.end()
        after = stem[after_index] if after_index < len(stem) else ""
        if before == "[" and after == "]":
            continue
        title_source = title_source.replace(match.group(0), " ", 1)

    title = _clean_part(title_source)
    for match in (codec_match, audio_match, subtitle_match, special_match):
        if match and match.start() >= quality_end:
            group_source = group_source.replace(match.group(0), " ", 1)
    release_group = _clean_part(group_source)
    # If there was no title before the quality tag (unusual ordering), fall back
    # to the whole stem with all recognized metadata removed.
    if not title:
        fallback = stem
        for pattern in (
            _QUALITY_PATTERN,
            _EPISODE_PATTERN,
            _CODEC_PATTERN,
            _AUDIO_PATTERN,
            _SUBTITLE_PATTERN,
            _SPECIAL_PATTERN,
        ):
            fallback = pattern.sub(" ", fallback)
        for pattern in _SEASON_EPISODE_PATTERNS:
            fallback = pattern.sub(" ", fallback)
        title = _clean_part(fallback)

    return {
        "title": title or Path(original).stem or "file",
        "season": season or "XX",
        "episode": episode or "XX",
        "episode_end": episode_end,
        "quality": quality_match.group(1) if quality_match else "Unknown",
        "audio": audio_match.group(1).replace("_", " ").replace("-", " ") if audio_match else "Unknown",
        "subtitles": subtitle_match.group(1).replace("_", " ").replace("-", " ") if subtitle_match else "Unknown",
        "codec": codec_match.group(1) if codec_match else "Unknown",
        "release_group": release_group or "Unknown",
        "special": special_match.group(1) if special_match else "",
    }


def render_task2_filename(original_filename: str, template: str) -> str:
    """Render the saved format, preserving the source extension unless overridden."""
    original = source_basename(original_filename)
    original_extension = Path(original).suffix
    fields = parse_task2_filename(original)
    rendered = _FIELD_RE.sub(
        lambda match: fields.get(match.group(1).lower(), ""),
        str(template or "").strip(),
    )
    # The /setrenameformat command validates placeholders. Keep unknown/incomplete
    # braces harmless if a template was edited directly in MongoDB.
    rendered = re.sub(r"\{[^{}]*\}", "", rendered)
    rendered = _WHITESPACE.sub(" ", rendered).strip(" .")
    rendered = re.sub(r"\[\s*\]|\(\s*\)", "", rendered)
    rendered = _WHITESPACE.sub(" ", rendered).strip(" .")

    if original_extension and not Path(rendered).suffix:
        rendered += original_extension
    return sanitize_filename(rendered)
