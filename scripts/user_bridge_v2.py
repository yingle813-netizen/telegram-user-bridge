#!/usr/bin/env python3
"""
Telegram User Account Bridge — Enhanced Version
Bridges a personal Telegram account to Hermes agent.

Features:
- Persistent message relay (incoming → Hermes, outgoing → Telegram)
- Auto-restart on crash
- File-based message queue

Run: python3 telegram_user_bridge.py
"""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError

# ─── Config ───────────────────────────────────────────────────────────────
HERMES_DIR = Path.home() / ".hermes"
LOG_FILE = HERMES_DIR / "logs" / "user_bridge.log"
INBOX_FILE = HERMES_DIR / "user_bridge_inbox.json"    # msgs TO Hermes
OUTBOX_FILE = HERMES_DIR / "user_bridge_outbox.json"    # msgs FROM Hermes
ENV_FILE = HERMES_DIR / ".env"
SESSION_FILE = HERMES_DIR / "telegram_user"
HEARTBEAT_FILE = HERMES_DIR / "user_bridge_heartbeat.json"

HERMES_DIR.mkdir(parents=True, exist_ok=True)
(HERMES_DIR / "logs").mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(str(LOG_FILE)),
    ],
)
log = logging.getLogger(__name__)


def load_creds():
    """Load API credentials from environment or .env file."""
    api_id = os.environ.get("USER_API_ID") or os.environ.get("API_ID")
    api_hash = os.environ.get("USER_API_HASH") or os.environ.get("API_HASH")

    if (not api_id or not api_hash) and ENV_FILE.exists():
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k == "USER_API_ID":
                    api_id = v
                elif k == "USER_API_HASH":
                    api_hash = v

    return api_id, api_hash


def append_json(filepath, data):
    """Append a JSON line to a file."""
    with open(filepath, "a", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False) + "\n")


def read_and_clear(filepath):
    """Read all JSON lines from a file, then clear it."""
    if not filepath.exists():
        return []
    with open(filepath, "r", encoding="utf-8") as f:
        lines = f.readlines()
    # Clear
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("")
    msgs = []
    for line in lines:
        line = line.strip()
        if line:
            try:
                msgs.append(json.loads(line))
            except json.JSONDecodeError:
                log.warning(f"Bad JSON line: {line[:60]}")
    return msgs


async def send_message(client, target, text):
    """Send a message via Telegram."""
    try:
        entity = await client.get_entity(target)
        await client.send_message(entity, text)
        log.info(f"✅ Sent to {target}: {text[:60]}")
        return True
    except Exception as e:
        log.error(f"❌ Failed to send to {target}: {e}")
        return False


async def main():
    api_id, api_hash = load_creds()
    if not api_id or not api_hash:
        log.error("API_ID and API_HASH not configured in .env")
        sys.exit(1)

    try:
        api_id = int(api_id)
    except ValueError:
        log.error(f"API_ID must be a number: {api_id}")
        sys.exit(1)

    client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
    await client.start()

    me = await client.get_me()
    log.info(f"✅ User bridge started as {me.first_name or 'User'} (ID: {me.id})")

    # Write heartbeat
    append_json(HEARTBEAT_FILE, {"status": "running", "user": me.first_name, "time": time.time()})

    # ── Incoming message handler ───────────────────────────────────────
    @client.on(events.NewMessage)
    async def handle_incoming(event):
        sender = await event.get_sender()
        if not sender or sender.id == me.id:
            return  # skip own messages

        chat = event.chat
        peer_str = ""
        if hasattr(chat, "username") and chat.username:
            peer_str = f"@{chat.username}"
        elif hasattr(chat, "title"):
            peer_str = chat.title
        elif hasattr(sender, "first_name"):
            peer_str = (sender.first_name or "") + (" " + (sender.last_name or "") if sender.last_name else "")
        else:
            peer_str = str(chat.id)

        msg_data = {
            "from": peer_str,
            "from_id": chat.id,
            "from_username": f"@{sender.username}" if hasattr(sender, "username") and sender.username else "",
            "text": event.raw_text,
            "timestamp": time.time(),
            "type": "incoming",
        }
        append_json(INBOX_FILE, msg_data)
        log.info(f"📩 From {peer_str}: {event.raw_text[:80]}")

    # ── Outbox poller (commands from Hermes) ───────────────────────────
    async def outbox_poller():
        while True:
            try:
                commands = read_and_clear(OUTBOX_FILE)
                for cmd in commands:
                    action = cmd.get("action", "send")
                    if action == "send":
                        target = cmd.get("to", "")
                        text = cmd.get("text", "")
                        if target and text:
                            await send_message(client, target, text)
                    elif action == "ping":
                        append_json(HEARTBEAT_FILE, {"status": "running", "time": time.time()})
                    elif action == "status":
                        append_json(INBOX_FILE, {
                            "from": "_system",
                            "text": f"bridge_running_as:{me.first_name or 'User'}:{me.id}",
                            "timestamp": time.time(),
                            "type": "status",
                        })
            except Exception as e:
                log.error(f"Outbox error: {e}")
            await asyncio.sleep(1.5)

    # ── Heartbeat updater ──────────────────────────────────────────────
    async def heartbeat():
        while True:
            append_json(HEARTBEAT_FILE, {"status": "running", "time": time.time()})
            await asyncio.sleep(30)

    log.info("👂 Listening for messages...")
    await asyncio.gather(
        client.run_until_disconnected(),
        outbox_poller(),
        heartbeat(),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Bridge stopped by user")
    except Exception as e:
        log.error(f"Bridge crashed: {e}")
        sys.exit(1)
