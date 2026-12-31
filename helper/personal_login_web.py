"""Owner-only, short-lived browser flow for Telegram personal-account login.

The browser talks directly to this existing service over HTTPS. OTPs and 2FA
passwords are forwarded in-memory to Pyrogram and are never written to MongoDB
or application logs.
"""

import html
import logging
import secrets
import time
from typing import Any

from aiohttp import web

from config import Config
from helper.personal_account import personal_account_manager

logger = logging.getLogger(__name__)

TOKEN_TTL_SECONDS = 600
_MAX_OTP_ATTEMPTS = 5
_LOGIN_TOKENS: dict[str, dict[str, Any]] = {}


def _base_url() -> str:
    value = (getattr(Config, "PUBLIC_BASE_URL", "") or "").strip()
    if not value:
        value = (getattr(Config, "RENDER_EXTERNAL_URL", "") or "").strip()
    if not value:
        host = (getattr(Config, "RENDER_EXTERNAL_HOSTNAME", "") or "").strip()
        if host:
            value = f"https://{host}"
    return value.rstrip("/")


async def create_login_url(owner_id: int) -> str:
    """Create a random bearer link that expires after ten minutes."""
    now = time.monotonic()
    expired = False
    for token, record in list(_LOGIN_TOKENS.items()):
        if record["expires_at"] <= now:
            _LOGIN_TOKENS.pop(token, None)
            expired = True
    if expired or (not _LOGIN_TOKENS and getattr(personal_account_manager, "_pending", None) is not None):
        await personal_account_manager.cancel_login()
    if _LOGIN_TOKENS:
        raise RuntimeError("A browser login link is already active. Use /cancel or wait for it to expire.")
    base = _base_url()
    if not base.startswith("https://"):
        raise RuntimeError("The public HTTPS URL is not configured. Set PUBLIC_BASE_URL to your Render HTTPS service URL.")
    token = secrets.token_urlsafe(32)
    _LOGIN_TOKENS[token] = {
        "owner_id": int(owner_id),
        "expires_at": now + TOKEN_TTL_SECONDS,
        "attempts": 0,
        "phase": "phone",
    }
    return f"{base}/personal-login/{token}"


def cancel_login_link(owner_id: int) -> bool:
    removed = False
    for token, record in list(_LOGIN_TOKENS.items()):
        if record["owner_id"] == int(owner_id):
            _LOGIN_TOKENS.pop(token, None)
            removed = True
    return removed


def _get_record(token: str) -> dict[str, Any] | None:
    record = _LOGIN_TOKENS.get(token)
    if not record:
        return None
    if record["expires_at"] <= time.monotonic():
        _LOGIN_TOKENS.pop(token, None)
        return None
    return record


def _page(title: str, body: str, token: str | None = None) -> web.Response:
    token_path = f"/personal-login/{token}" if token else "/"
    content = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>{html.escape(title)} · ANIFLIX</title>
<style>body{{font-family:system-ui,-apple-system,sans-serif;background:#10131c;color:#f4f6fb;margin:0;padding:24px;min-height:100vh;display:grid;place-items:center}}main{{width:min(100%,440px);background:#1b2130;border:1px solid #343d50;border-radius:18px;padding:24px;box-sizing:border-box}}h1{{font-size:22px;margin-top:0}}p{{color:#c5ccda;line-height:1.5}}label{{display:block;margin:18px 0 7px}}input{{box-sizing:border-box;width:100%;padding:13px;border-radius:9px;border:1px solid #536078;background:#0f1420;color:white;font-size:16px}}button{{margin-top:18px;width:100%;padding:13px;border:0;border-radius:9px;background:#4778ef;color:white;font-size:16px;font-weight:650}}.note{{font-size:13px;color:#aeb8ca}}.error{{color:#ffb7b7}}.ok{{color:#a7efc0}}</style></head>
<body><main><h1>🍥 ANIFLIX · {html.escape(title)}</h1>{body}</main></body></html>"""
    response = web.Response(text=content, content_type="text/html", charset="utf-8")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response


def _form(token: str, phase: str, prompt: str, input_type: str = "text", error: str = "") -> web.Response:
    escaped_error = f'<p class="error">{html.escape(error)}</p>' if error else ""
    autocomplete = "off" if phase != "phone" else "tel"
    body = f"""<p>{html.escape(prompt)}</p>{escaped_error}
<form method="post" action="/personal-login/{token}/{phase}" autocomplete="off">
<label for="value">{html.escape({'phone':'Phone number','code':'Telegram login code','password':'Two-step verification password'}[phase])}</label>
<input id="value" name="value" type="{input_type}" autocomplete="{autocomplete}" required autofocus>
<button type="submit">Continue</button></form>
<p class="note">This private, temporary page is for the owner-initiated login only. Never share this link or your login code. Inputs are not stored or logged.</p>"""
    return _page("Personal Account Login", body, token)


async def login_page(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    record = _get_record(token)
    if not record:
        return _page("Link expired", "<p class='error'>This login link is invalid or expired. Return to the Control Bot and send /login again.</p>")
    phase = record["phase"]
    prompts = {
        "phone": "Enter your Telegram phone number with the country code.",
        "code": "Enter the login code Telegram sent to your account.",
        "password": "Two-step verification is enabled. Enter your Telegram password.",
    }
    types = {"phone": "tel", "code": "text", "password": "password"}
    return _form(token, phase, prompts[phase], types[phase])


async def submit_phone(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    record = _get_record(token)
    if not record or record["phase"] != "phone":
        return _page("Link expired", "<p class='error'>This login step is no longer valid. Start again with /login.</p>")
    try:
        data = await request.post()
        phone = str(data.get("value", "")).strip()
        await personal_account_manager.begin_login(phone)
        record["phase"] = "code"
        return _form(token, "code", "Telegram has been asked to send a login code. Enter it below.")
    except ValueError as exc:
        return _form(token, "phone", "Enter your Telegram phone number with the country code.", "tel", str(exc))
    except Exception as exc:
        logger.warning("Browser personal-login phone step failed (%s)", type(exc).__name__)
        return _form(token, "phone", "Enter your Telegram phone number with the country code.", "tel", "Telegram could not start the login request. Check the number and try again.")


async def submit_code(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    record = _get_record(token)
    if not record or record["phase"] != "code":
        return _page("Login step expired", "<p class='error'>This login step is no longer valid. Start again with /login.</p>")
    try:
        data = await request.post()
        code = str(data.get("value", "")).strip()
        result = await personal_account_manager.verify_code(code)
        if result == "password_required":
            record["phase"] = "password"
            return _form(token, "password", "Two-step verification is enabled. Enter your Telegram password.", "password")
        _LOGIN_TOKENS.pop(token, None)
        return _page("Login successful", "<p class='ok'>Personal Telegram account connected successfully. You can close this page and check /loginstatus in the Control Bot.</p>")
    except Exception as exc:
        name = type(exc).__name__
        if name == "PhoneCodeInvalid":
            record["attempts"] += 1
            if record["attempts"] >= _MAX_OTP_ATTEMPTS:
                _LOGIN_TOKENS.pop(token, None)
                await personal_account_manager.cancel_login()
                return _page("Login cancelled", "<p class='error'>Too many incorrect attempts. Start again with /login.</p>")
            return _form(token, "code", "Enter the login code Telegram sent to your account.", "text", "Incorrect code. Please try again.")
        if name == "PhoneCodeExpired":
            _LOGIN_TOKENS.pop(token, None)
            await personal_account_manager.cancel_login()
            return _page("Code expired", "<p class='error'>The Telegram code expired. Start again with /login.</p>")
        if name == "FloodWait":
            _LOGIN_TOKENS.pop(token, None)
            await personal_account_manager.cancel_login()
            return _page("Please wait", "<p class='error'>Telegram temporarily rate-limited this login. Wait before trying again.</p>")
        logger.warning("Browser personal-login code step failed (%s)", name)
        return _form(token, "code", "Enter the login code Telegram sent to your account.", "text", "Verification failed. Check the code or restart the login.")


async def submit_password(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    record = _get_record(token)
    if not record or record["phase"] != "password":
        return _page("Login step expired", "<p class='error'>This login step is no longer valid. Start again with /login.</p>")
    try:
        data = await request.post()
        password = str(data.get("value", ""))
        await personal_account_manager.verify_password(password)
        _LOGIN_TOKENS.pop(token, None)
        return _page("Login successful", "<p class='ok'>Personal Telegram account connected successfully. You can close this page and check /loginstatus in the Control Bot.</p>")
    except Exception as exc:
        name = type(exc).__name__
        if name == "PasswordHashInvalid":
            return _form(token, "password", "Two-step verification is enabled. Enter your Telegram password.", "password", "Incorrect password. Please try again.")
        if name == "FloodWait":
            _LOGIN_TOKENS.pop(token, None)
            await personal_account_manager.cancel_login()
            return _page("Please wait", "<p class='error'>Telegram temporarily rate-limited this login. Wait before trying again.</p>")
        logger.exception("Browser personal-login password step failed (%s)", name)
        _LOGIN_TOKENS.pop(token, None)
        try:
            await personal_account_manager.cancel_login()
        except Exception:
            logger.exception("Could not clean up the pending personal-login client")
        return _page(
            "Login could not be completed",
            "<p class='error'>ANIFLIX could not finish activating or saving the Telegram session. "
            "This does not necessarily mean the 2FA password was incorrect. Check /loginstatus "
            "and the service logs before starting another login.</p>",
        )


routes = web.RouteTableDef()
routes.get("/personal-login/{token}")(login_page)
routes.post("/personal-login/{token}/phone")(submit_phone)
routes.post("/personal-login/{token}/code")(submit_code)
routes.post("/personal-login/{token}/password")(submit_password)
