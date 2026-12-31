"""Private-chat controls for the ANIFLIX Task 3 automation."""
from __future__ import annotations

import logging

from pyrogram import Client, filters

from helper.auth import is_admin_user
from helper.personal_task3 import cancel_current_task

logger = logging.getLogger(__name__)


@Client.on_message(filters.private & filters.command("canceltask"))
async def cancel_anime_autopost_task(client: Client, message):
    """Stop the active Task 3 batch from the ANIFLIX bot's private chat."""
    user = getattr(message, "from_user", None)
    if not is_admin_user(user):
        await message.reply_text("⛔ Only the configured ANIFLIX owner/admin can cancel an active task.")
        return

    try:
        result = await cancel_current_task(client)
    except Exception:
        logger.exception("/canceltask failed")
        await message.reply_text("❌ I couldn't cancel the current task because of an internal error. Check the Render logs.")
        return

    if not result.get("cancelled"):
        await message.reply_text("ℹ️ There is no active Anime Auto-Post task to cancel.")
        return

    title = str(result.get("title") or "the current anime")
    await message.reply_text(
        f"🛑 **Task cancelled successfully.**\n\n"
        f"Anime: **{title}**\n"
        "Pending file selections and output collection have been stopped. "
        "You can start a new task now."
    )
