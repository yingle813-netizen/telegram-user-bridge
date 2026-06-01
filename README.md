# Telegram User Bridge

Hermes Agent plugin + scripts for bridging a real Telegram user account (MTProto/Telethon).

Uses Telethon to connect as an actual Telegram user — supports groups, DMs, and acting as the user's identity.

## Structure

```
plugins/telegram_user/   — Hermes plugin (adapter.py + plugin.yaml)
scripts/                 — Login, bridge, send, check utilities
```

## Setup

1. Get `API_ID` + `API_HASH` from https://my.telegram.org/apps
2. Set env vars:
   ```
   TELEGRAM_USER_API_ID=12345
   TELEGRAM_USER_API_HASH=your_hash
   TELEGRAM_USER_PHONE=+855123456789
   ```
3. Run first-time login, then restart Hermes gateway

## Deploy

```
scp -r plugins/ scripts/ root@server:~/.hermes/
```
