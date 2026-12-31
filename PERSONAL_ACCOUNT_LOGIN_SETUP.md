# ANIFLIX Personal Telegram Account Login

This update adds personal-account login and the three requested setup commands to the existing Auto Poster bot. It does not add the automatic file-monitoring, forwarding, renaming, Document-selection, or publishing workflow.

## Render environment variables

Keep the old bot's existing `API_ID`, `API_HASH`, `BOT_TOKEN`, `DB_URL`, and other environment variables unchanged. Add:

- `OWNER_ID` — your Telegram numeric user ID. This is used to restrict `/login`, `/logout`, `/loginstatus`, and `/cancel`.
- `PERSONAL_SESSION_ENCRYPTION_KEY` — a new Fernet key used to encrypt the saved personal-account session in MongoDB.
- `PUBLIC_BASE_URL` — optional. Set it to the public HTTPS URL of the Render web service if Render's automatic external URL is not detected.

Generate a Fernet key locally with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Copy the generated value into Render as `PERSONAL_SESSION_ENCRYPTION_KEY`. Keep it private and do not regenerate it after login, because the existing encrypted session will no longer be decryptable with a different key.

## Login commands

- `/login` — creates a short-lived private HTTPS login link.
- `/loginstatus` — checks whether the personal account is connected.
- `/cancel` — cancels a pending login attempt or revokes the active login link.
- `/logout` — disconnects the personal account and removes its saved session.

The phone number, Telegram login code, and optional two-step verification password are entered on the temporary HTTPS page, not in the bot chat. The session is encrypted before being stored in the existing MongoDB database.

## Requested configuration commands

- `/setrenamebot @Pyrorenamebotbot_bot`
- `/setanimefilechannel -1003619421081`
- `/setrenameformat @ANIFLIXANIMETAMIL - {title} S{season} Ep{episode} [{quality}] [Tamil].mkv`

These commands only save configuration values. They do not start an automatic processing workflow.
