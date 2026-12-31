"""Owner-only commands that open the secure browser-based Telegram login."""

import logging

from pyrogram import Client, filters

from config import Config
from helper.personal_account import personal_account_manager
from helper.personal_login_web import cancel_login_link, create_login_url

logger = logging.getLogger(__name__)


def _owner_id():
    configured = getattr(Config, "OWNER_ID", None)
    if configured:
        return int(configured)
    ids = set(getattr(Config, "ADMIN", []) or [])
    return next(iter(ids)) if len(ids) == 1 else None


def _is_owner(user_id) -> bool:
    owner = _owner_id()
    try:
        return owner is not None and int(user_id) == int(owner)
    except (TypeError, ValueError):
        return False


async def _deny(message):
    await message.reply_text("⛔ Only the configured owner can use personal-account login commands.")


@Client.on_message(filters.private & filters.command("login"))
async def personal_login_command(client: Client, message):
    user = message.from_user
    if not user or not _is_owner(user.id):
        return await _deny(message)
    if not personal_account_manager.configured:
        return await message.reply_text(
            "⚠️ Personal login is not configured. Check API_ID, API_HASH and "
            "PERSONAL_SESSION_ENCRYPTION_KEY in Render."
        )
    if personal_account_manager.client and personal_account_manager.client.is_connected:
        return await message.reply_text("Your personal Telegram account is already connected. Use /logout first.")
    try:
        url = await create_login_url(user.id)
    except Exception as exc:
        logger.warning("Could not create personal login link (%s)", type(exc).__name__)
        return await message.reply_text(
            "⚠️ Could not create the secure login page. Check the service HTTPS URL and whether another login link is active."
        )
    await message.reply_text(
        "🔐 **Secure Telegram login page**\n\n"
        "Open this private link to enter your phone number, Telegram code and 2FA password. "
        "Those details will not be requested in this bot chat.\n\n"
        f"{url}\n\n"
        "The link expires in 10 minutes. Do not share it. Use /cancel to revoke it."
    )


@Client.on_message(filters.private & filters.command("logout"))
async def personal_logout_command(client: Client, message):
    user = message.from_user
    if not user or not _is_owner(user.id):
        return await _deny(message)
    cancel_login_link(user.id)
    try:
        await personal_account_manager.logout()
        client.personal_client = None
        await message.reply_text(
            "✅ Personal Telegram account logged out. Its saved session was removed. "
            "The Control Bot is still running."
        )
    except Exception as exc:
        logger.error("Personal-account logout failed (%s)", type(exc).__name__)
        await message.reply_text("⚠️ Logout could not be completed. Please try again.")


@Client.on_message(filters.private & filters.command("loginstatus"))
async def personal_login_status_command(client: Client, message):
    user = message.from_user
    if not user or not _is_owner(user.id):
        return await _deny(message)
    try:
        status = await personal_account_manager.status()
    except Exception as exc:
        logger.error("Personal-account status query failed (%s)", type(exc).__name__)
        return await message.reply_text("⚠️ Could not read personal-account status from MongoDB.")
    if status.get("logged_in") and status.get("valid"):
        username = f"@{status['username']}" if status.get("username") else "Not set"
        text = (
            "🟢 **Personal account: Logged in**\n"
            "Session validity: **Valid (connected)**\n"
            f"Account: `{status.get('first_name') or 'Unknown'}`\n"
            f"Username: `{username}`\n"
            f"Telegram ID: `{status.get('user_id')}`"
        )
    else:
        text = (
            "🔴 **Personal account: Logged out / disconnected**\n"
            "Session validity: **Not currently validated**\n"
            f"Details: {status.get('detail') or 'No active connection.'}"
        )
    await message.reply_text(text)


@Client.on_message(filters.private & filters.command("cancel"))
async def personal_login_cancel_command(client: Client, message):
    user = message.from_user
    if not user or not _is_owner(user.id):
        return await _deny(message)
    revoked = cancel_login_link(user.id)
    cancelled = await personal_account_manager.cancel_login()
    await message.reply_text(
        "Login link and pending authentication cancelled."
        if (revoked or cancelled)
        else "There is no active personal-account login attempt."
    )
