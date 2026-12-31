"""Configuration commands for the personal-account Rename Bot setup.

This module intentionally contains no channel monitoring, forwarding, rename
interaction, document-button selection, or publishing automation.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from pyrogram import Client, filters

from helper.auth import is_admin_user
from helper.database import codeflixbots
from helper.personal_account import get_personal_client

logger = logging.getLogger(__name__)
SETTINGS_COLLECTION = "anime_autopost_settings"
SETTINGS_ID = "primary"
SUPPORTED_FIELDS = {
    "title", "season", "episode", "episode_end", "quality", "audio",
    "subtitles", "codec", "release_group", "special",
}
FIELD_RE = re.compile(r"\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}")


def _collection():
    return codeflixbots.codeflixbots[SETTINGS_COLLECTION]


def _argument(message) -> str:
    parts = (getattr(message, "text", "") or "").split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


async def _allowed(message) -> bool:
    user = getattr(message, "from_user", None)
    if user and is_admin_user(user):
        return True
    await message.reply_text("⛔ Only the configured ANIFLIX owner/admin can change these settings.")
    return False


async def _need_personal_account(message):
    personal = get_personal_client()
    if personal is None:
        await message.reply_text("⚠️ First connect your personal Telegram account using /login.")
    return personal


@Client.on_message(filters.private & filters.command("setanimefilechannel"))
async def set_anime_file_channel(client: Client, message):
    if not await _allowed(message):
        return
    raw = _argument(message)
    if not raw:
        return await message.reply_text(
            "Usage: `/setanimefilechannel -1001234567890` or `/setanimefilechannel @ChannelUsername`"
        )
    personal = await _need_personal_account(message)
    if personal is None:
        return
    target = raw.split()[0]
    try:
        chat = await personal.get_chat(int(target) if target.lstrip("-").isdigit() else target)
    except Exception as exc:
        logger.info("Anime File Channel lookup failed (%s)", type(exc).__name__)
        return await message.reply_text(
            "❌ I couldn't access that channel using your logged-in Telegram account. "
            "Check the ID/username and make sure your account joined it."
        )
    if str(getattr(chat, "type", "")).lower().endswith("private"):
        return await message.reply_text("❌ Please set a channel, not a private chat.")
    title = getattr(chat, "title", None) or getattr(chat, "username", None) or str(chat.id)
    await _collection().update_one(
        {"_id": SETTINGS_ID},
        {"$set": {
            "anime_file_channel_id": int(chat.id),
            "anime_file_channel_title": title,
            "updated_at": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    await message.reply_text(
        "✅ Anime File Channel saved.\n\n"
        f"Channel: **{title}**\nID: `{chat.id}`\n\n"
        "Your logged-in personal account must remain a member of this channel."
    )


@Client.on_message(filters.private & filters.command("setrenamebot"))
async def set_rename_bot(client: Client, message):
    if not await _allowed(message):
        return
    raw = _argument(message)
    if not raw:
        return await message.reply_text("Usage: `/setrenamebot @ExistingRenameBot`")
    personal = await _need_personal_account(message)
    if personal is None:
        return
    target = raw.split()[0]
    try:
        chat = await personal.get_chat(int(target) if target.lstrip("-").isdigit() else target)
    except Exception as exc:
        logger.info("Rename Bot lookup failed (%s)", type(exc).__name__)
        return await message.reply_text(
            "❌ I couldn't open that Rename Bot chat. Check its username and start the bot once from your logged-in account."
        )
    username = getattr(chat, "username", None) or target.lstrip("@")
    await _collection().update_one(
        {"_id": SETTINGS_ID},
        {"$set": {
            "rename_bot_id": int(chat.id),
            "rename_bot_username": username,
            "updated_at": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    await message.reply_text(f"✅ Rename Bot saved.\nBot: `@{username}`\nChat ID: `{chat.id}`")


@Client.on_message(filters.private & filters.command("setrenameformat"))
async def set_rename_format(client: Client, message):
    if not await _allowed(message):
        return
    template = _argument(message)
    if not template:
        return await message.reply_text(
            "Send the format after the command. Supported fields: "
            "`{title}`, `{season}`, `{episode}`, `{episode_end}`, `{quality}`, "
            "`{audio}`, `{subtitles}`, `{codec}`, `{release_group}`, `{special}`."
        )
    if len(template) > 250:
        return await message.reply_text("❌ Keep the filename format under 250 characters.")
    fields = [match.group(1).lower() for match in FIELD_RE.finditer(template)]
    unknown = sorted(set(fields) - SUPPORTED_FIELDS)
    if unknown:
        names = ", ".join("{" + name + "}" for name in unknown)
        return await message.reply_text(f"❌ Unsupported field(s): {names}")
    residue = FIELD_RE.sub("", template)
    if "{" in residue or "}" in residue:
        return await message.reply_text("❌ A placeholder has an invalid or incomplete brace pair.")
    if "title" not in fields:
        return await message.reply_text("❌ The format must include `{title}`.")
    await _collection().update_one(
        {"_id": SETTINGS_ID},
        {"$set": {"rename_format": template, "updated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )
    await message.reply_text("✅ Episode filename format saved:\n\n`" + template + "`")
