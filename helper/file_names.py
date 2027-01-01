"""Pure filename parsing and formatting helpers (no Telegram dependencies)."""

import re
from pathlib import Path

_MEDIA_EXT_RE = re.compile(
    r"(?i)\.(?:mp4|mkv|mov|webm|avi|m4v|ts|mpeg|mpg|wmv|flv|3gp|ogv|vob|mts|m2ts|mp3|m4a|aac|flac|wav|ogg|opus|wma|alac|aiff)$"
)

_SEASON_EPISODE_RANGE_PATTERNS = (
    re.compile(
        r"(?i)\bS(?:eason)?[ ._-]*0*(\d{1,2})[ ._-]*E(?:P|pisode)?s?[ ._-]*0*(\d{1,6})\s*[-–~]\s*0*(\d{1,6})\b"
    ),
    re.compile(
        r"(?i)\bSeason[ ._-]*0*(\d{1,2})[ ._-]*Episodes?[ ._-]*0*(\d{1,6})\s*[-–~]\s*0*(\d{1,6})\b"
    ),
    re.compile(
        r"(?i)\b(?:Episodes?|EPs?|EPIs?|E)[ ._-]*0*(\d{1,6})\s*[-–~]\s*0*(\d{1,6})\b"
    ),
)

_SEASON_EPISODE_PATTERNS = (
    re.compile(
        r"(?i)\bS(?:eason)?[ ._-]*0*(\d{1,2})[ ._-]*E(?:P|pisode)?[ ._-]*0*(\d{1,6})\b"
    ),
    re.compile(r"(?i)\bSeason[ ._-]*0*(\d{1,2})[ ._-]*Episode[ ._-]*0*(\d{1,6})\b"),
    re.compile(r"(?i)\b(?:Episode|EP|EPI|E)[ ._-]*0*(\d{1,6})\b"),
)

_SEASON_ONLY_PATTERN = re.compile(r"(?i)\b(?:Season|S)[ ._-]*0*(\d{1,2})\b")

_QUALITY_PATTERNS = (
    re.compile(r"(?i)\b(2160p|1440p|1080p|720p|480p|360p|240p)\b"),
    re.compile(r"(?i)\b(4k|8k|2k)\b"),
    re.compile(r"(?i)\b(HDRip|HDTV|WEB-DL|WEBRip|BluRay|BRRip)\b"),
    re.compile(r"(?i)\b(4kX264|4kX265|X264|X265|H264|H265|HEVC|AV1)\b"),
)

_AUDIO_PATTERNS = (
    (re.compile(r"(?i)\b(?:dual[\s._-]*audio|dual)\b"), "Dual Audio"),
    (re.compile(r"(?i)\b(?:multi[\s._-]*audio|multi)\b"), "Multi Audio"),
    (re.compile(r"(?i)\b(?:tamil[\s._-]*audio|tamil|tam)\b"), "Tamil"),
    (re.compile(r"(?i)\b(?:telugu[\s._-]*audio|telugu|tel)\b"), "Telugu"),
    (re.compile(r"(?i)\b(?:hindi[\s._-]*audio|hindi|hin)\b"), "Hindi"),
    (re.compile(r"(?i)\b(?:japanese[\s._-]*audio|japanese|jpn|jap)\b"), "Japanese"),
    (re.compile(r"(?i)\b(?:english[\s._-]*audio|english|eng|eng[\s._-]*dub|dubbed|dub)\b"), "English"),
    (re.compile(r"(?i)\b(?:korean[\s._-]*audio|korean|kor)\b"), "Korean"),
    (re.compile(r"(?i)\b(?:eng[\s._-]*sub|subbed|sub)\b"), "Sub"),
)

_NOISE_TAGS = (
    re.compile(r"\[[^\]]*\]|\([^)]*\)|\b[0-9a-fA-F]{8}\b"),
    re.compile(
        r"(?i)\b(?:10bit|8bit|hi10p|aac|ac3|eac3|dts|flac|mp3|opus|5\.1|2\.0|uncensored|censored|repack|proper|v\d+)\b"
    ),
    re.compile(r"(?i)\b(?:by|uploaded\s+by|encoded\s+by|rip\s+by|source)\b[:\s._-]*[A-Za-z0-9_-]*"),
    re.compile(r"(?<![\w])@[A-Za-z0-9_]{2,}"),
)

_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")


def source_basename(filename: str | None, fallback: str = "file") -> str:
    """Return a safe basename from a client-supplied filename."""
    raw = str(filename or fallback).replace("\\", "/")
    basename = raw.rsplit("/", 1)[-1].strip()
    return basename or fallback


def _format_episode_range(start_raw: str, end_raw: str | None) -> str:
    start_val = str(int(start_raw))
    if not end_raw:
        return start_val
    end_val = str(int(end_raw))
    if int(end_val) < int(start_val):
        return start_val
    return f"{start_val}-{end_val}" if int(end_val) != int(start_val) else start_val


def extract_season_episode(filename: str) -> tuple[str | None, str | None]:
    """Extract season and episode (or episode range) without inventing missing values."""
    name = source_basename(filename)
    for pattern in _SEASON_EPISODE_RANGE_PATTERNS:
        match = pattern.search(name)
        if not match:
            continue
        groups = match.groups()
        if len(groups) == 3:
            return str(int(groups[0])), _format_episode_range(groups[1], groups[2])
        if len(groups) == 2:
            return None, _format_episode_range(groups[0], groups[1])

    for pattern in _SEASON_EPISODE_PATTERNS:
        match = pattern.search(name)
        if not match:
            continue
        groups = match.groups()
        if len(groups) == 2:
            return str(int(groups[0])), str(int(groups[1]))
        return None, str(int(groups[0]))

    season_match = _SEASON_ONLY_PATTERN.search(name)
    if season_match:
        return str(int(season_match.group(1))), None

    return None, None


def extract_quality(filename: str) -> str:
    """Extract common video quality/codec labels from a filename."""
    name = source_basename(filename)
    for pattern in _QUALITY_PATTERNS:
        match = pattern.search(name)
        if match:
            return match.group(1)
    return "Unknown"


def extract_audio_language(filename: str) -> str | None:
    """Extract explicit audio/dub/sub language information if present."""
    name = source_basename(filename)
    for pattern, label in _AUDIO_PATTERNS:
        if pattern.search(name):
            return label
    return None


def canonical_quality(filename_or_quality: str) -> str | None:
    """Return one of the three supported publication qualities, or None."""
    raw = str(filename_or_quality or "").strip().lower()
    if raw in {"480p", "720p", "1080p"}:
        return raw
    quality = extract_quality(raw).lower()
    return quality if quality in {"480p", "720p", "1080p"} else None


def normalize_anime_title(value: str) -> str:
    """Normalize a title for safe exact matching between files and channel routes."""
    text = source_basename(str(value or "")).strip()
    if _MEDIA_EXT_RE.search(text):
        text = Path(text).stem
    text = re.sub(
        r"(?i)^\s*@?aniflix(?:\s+network)?(?:\s+tamil)?\s*[-|:]+\s*",
        "",
        text,
    )
    text = re.sub(r"(?i)^\s*@?aniflixanimetamil\s*[-|:]+\s*", "", text)
    for pattern in _SEASON_EPISODE_RANGE_PATTERNS + _SEASON_EPISODE_PATTERNS:
        text = pattern.sub(" ", text)
    text = _SEASON_ONLY_PATTERN.sub(" ", text)
    for pattern in _QUALITY_PATTERNS:
        text = pattern.sub(" ", text)
    for pattern, _ in _AUDIO_PATTERNS:
        text = pattern.sub(" ", text)
    for pattern in _NOISE_TAGS:
        text = pattern.sub(" ", text)
    text = text.replace("@ANIFLIXANIMETAMIL", " ")
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"[^\w\s'-]", " ", text, flags=re.UNICODE)
    text = _WHITESPACE.sub(" ", text).strip(" .-_[]()")
    return text.casefold()


def extract_title(filename: str) -> str:
    """Build a clean anime title by stripping release/channel tags and episode markers."""
    basename = source_basename(filename)
    stem = Path(basename).stem if _MEDIA_EXT_RE.search(basename) else basename
    stem = re.sub(
        r"(?i)^\s*@?aniflix(?:\s+network)?(?:\s+tamil)?\s*[-|:]+\s*",
        "",
        stem,
    )
    stem = re.sub(r"(?i)^\s*@?aniflixanimetamil\s*[-|:]+\s*", "", stem)

    for pattern in _SEASON_EPISODE_RANGE_PATTERNS + _SEASON_EPISODE_PATTERNS:
        stem = pattern.sub(" ", stem)
    stem = _SEASON_ONLY_PATTERN.sub(" ", stem)
    for pattern in _QUALITY_PATTERNS:
        stem = pattern.sub(" ", stem)
    for pattern, _ in _AUDIO_PATTERNS:
        stem = pattern.sub(" ", stem)
    for pattern in _NOISE_TAGS:
        stem = pattern.sub(" ", stem)

    stem = re.sub(r"\s*[-–~]\s*\d{1,6}\b\s*$", " ", stem)
    stem = re.sub(r"[._]+", " ", stem)
    stem = _WHITESPACE.sub(" ", stem).strip(" .-_[]()")
    stem = re.sub(r"\s*[-–—~|]+\s*$", "", stem).strip(" .-_[]()")
    stem = re.sub(r"^\s*[-–—~|]+\s*", "", stem).strip(" .-_[]()")
    return stem or Path(basename).stem or "file"


def parse_anime_metadata(filename: str) -> dict[str, str | None]:
    """Return detected title, season, episode/range, quality, audio, and extension."""
    original = source_basename(filename)
    path_obj = Path(original)
    ext = path_obj.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", path_obj.suffix) else ""
    season, episode = extract_season_episode(original)
    raw_quality = extract_quality(original)
    quality = None if raw_quality == "Unknown" else raw_quality
    audio = extract_audio_language(original)
    title = extract_title(original)
    return {
        "title": title or None,
        "season": season,
        "episode": episode,
        "quality": quality,
        "audio": audio,
        "ext": ext,
    }


def sanitize_filename(filename: str, max_length: int = 240) -> str:
    """Remove path/control/reserved characters and keep a single filename."""
    filename = str(filename or "renamed_file").replace("\\", "_").replace("/", "_")
    filename = _INVALID_FILENAME_CHARS.sub("_", filename)
    filename = _WHITESPACE.sub(" ", filename).strip(" .")
    if not filename or filename in {".", ".."}:
        filename = "renamed_file"

    path = Path(filename)
    suffix = path.suffix
    stem = path.stem
    if len(filename) > max_length:
        available = max(1, max_length - len(suffix))
        filename = stem[:available] + suffix
    return filename


def render_filename(original_filename: str, template: str, overrides: dict | None = None) -> str:
    """Resolve supported placeholders using detected or provided values."""
    original = source_basename(original_filename)
    parsed = parse_anime_metadata(original)
    extra = overrides or {}

    title = str(extra.get("title") or parsed.get("title") or "file").strip()
    season_raw = extra.get("season") if extra.get("season") is not None else parsed.get("season")
    episode_raw = (
        extra.get("episode_range")
        if extra.get("episode_range") is not None
        else (extra.get("episode") if extra.get("episode") is not None else parsed.get("episode"))
    )
    quality_raw = (
        extra.get("quality")
        if extra.get("quality") is not None
        else parsed.get("quality")
    )
    audio_raw = extra.get("audio") if extra.get("audio") is not None else parsed.get("audio")
    ext_raw = extra.get("ext") if extra.get("ext") is not None else parsed.get("ext") or ""
    extension = str(ext_raw).strip()
    if extension and not extension.startswith("."):
        extension = f".{extension}"

    season_val = str(season_raw).strip() if season_raw not in (None, "") else ""
    episode_val = str(episode_raw).strip() if episode_raw not in (None, "") else ""
    quality_val = str(quality_raw).strip() if quality_raw not in (None, "", "Unknown") else ""
    audio_val = str(audio_raw).strip() if audio_raw not in (None, "") else ""

    text = str(template or "{title} [S{season}E{episode}] [{quality}]").strip()
    text = re.sub(r"(?i)\bSseason\b", "S{season}", text)
    text = re.sub(r"(?i)\bEepisode\b", "E{episode}", text)
    text = re.sub(r"(?i)(?<!\{)\bquality\b(?!\})", "{quality}", text)

    values = {
        "title": title,
        "anime": title,
        "season": season_val,
        "episode": episode_val,
        "episode_range": episode_val,
        "quality": quality_val,
        "audio": audio_val,
        "ext": extension.lstrip("."),
    }

    for key, val in values.items():
        placeholder_re = re.compile(r"\{\s*" + re.escape(key) + r"\s*\}", re.IGNORECASE)
        if val:
            text = placeholder_re.sub(lambda _m, v=val: v, text)
        else:
            # Remove surrounding brackets/parens or label prefixes when a field is unknown.
            text = re.sub(
                r"\[[^\]]*\{\s*" + re.escape(key) + r"\s*\}[^\]]*\]",
                "",
                text,
                flags=re.IGNORECASE,
            )
            text = re.sub(
                r"\([^)]*\{\s*" + re.escape(key) + r"\s*\}[^)]*\)",
                "",
                text,
                flags=re.IGNORECASE,
            )
            text = re.sub(
                r"\b(?:s|season|ep|episode|audio)\s*\{\s*" + re.escape(key) + r"\s*\}",
                "",
                text,
                flags=re.IGNORECASE,
            )
            text = placeholder_re.sub("", text)

    text = re.sub(r"\{[^{}]*\}", "", text)
    text = _WHITESPACE.sub(" ", text).strip(" .")
    text = re.sub(r"\[\s*\]|\(\s*\)", "", text)
    text = _WHITESPACE.sub(" ", text).strip(" .")

    if extension and not text.lower().endswith(extension.lower()):
        text += extension

    return sanitize_filename(text)


def metadata_enabled(value) -> bool:
    """Accept legacy DB values (True, 'On', 'Off') consistently."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "enabled"}


def format_caption(template: str | None, filename: str, filesize: int, duration: int | None) -> str:
    """Fill the caption placeholders documented by the bot."""
    if not template:
        return filename

    size = _human_bytes(filesize)
    duration_text = _duration_text(duration)
    values = {
        "filename": filename,
        "filesize": size,
        "duration": duration_text,
    }
    result = str(template)
    for key, value in values.items():
        result = re.sub(
            r"\{" + re.escape(key) + r"\}",
            lambda _match, replacement=value: replacement,
            result,
            flags=re.IGNORECASE,
        )
    return result


def _human_bytes(value: int) -> str:
    size = float(max(0, value or 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.2f} TB"


def _duration_text(seconds: int | None) -> str:
    if seconds is None:
        return "Unknown"
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return "Unknown"
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
