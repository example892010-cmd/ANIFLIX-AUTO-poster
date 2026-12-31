"""Owner controls for the sequential Task 3 Rename Bot workflow."""
from __future__ import annotations

import logging

from pyrogram import Client, filters, StopPropagation

from helper.auth import is_admin_user
from helper.personal_task3 import cancel_current_task

logger = logging.getLogger(__name__)


@Client.on_message(filters.private & filters.command(["canceltask"]), group=-9)
async def cancel_task3(client: Client, message):
    """Stop the active Task 3 run without deleting saved batch filename presets."""
    user = getattr(message, "from_user", None)
    if not is_admin_user(user):
        await message.reply_text("⛔ Owner/admin only.")
        raise StopPropagation

    try:
        result = await cancel_current_task(bot_client=client)
    except Exception:
        logger.exception("/canceltask failed while cancelling Task 3")
        await message.reply_text("❌ Could not safely cancel the active Task 3. Check the Render logs.")
        raise StopPropagation

    if not result.get("cancelled"):
        await message.reply_text("ℹ️ There is no active Task 3 to cancel.")
    else:
        await message.reply_text(
            "✅ **Task 3 cancelled.**\n\n"
            f"Anime: **{result.get('title') or 'Anime'}**\n"
            "Pending Task 3 work has been stopped. Saved Batch 1–5 filename presets are unchanged."
        )
    raise StopPropagation
