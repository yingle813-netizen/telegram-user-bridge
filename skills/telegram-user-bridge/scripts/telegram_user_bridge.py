#!/usr/bin/env python3
"""
Telegram User Account Bridge (MTProto via Telethon)
Bridges a personal Telegram account to Hermes Gateway via file-based message queue.

Usage:
  First run (login):  python3 telegram_user_bridge.py login
  Run in background:  python3 telegram_user_bridge.py run

Requires API_ID and API_HASH in ~/.hermes/.env or environment.
"""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

from telethon import TelegramClient, events

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(str(Path.home() / ".hermes" / "logs" / "user_bridge.log")),
    ],
)
log = logging.getLogger(__name__)

HERMES_DIR = Path.home() / ".hermes"
ENV_FILE = HERMES_DIR / ".env"
SESSION_FILE = HERMES_DIR / "telegram_user"
INBOX_FILE = HERMES_DIR / "user_bridge_inbox.json"
OUTBOX_FILE = HERMES_DIR / "user_bridge_outbox.json"


def load_env():
    """Load API credentials from .env file."""
    api_id = os.environ.get("USER_API_ID") or os.environ.get("API_ID")
    api_hash = os.environ.get("USER_API_HASH") or os.environ.get("API_HASH")

    if not api_id or not api_hash and ENV_FILE.exists():
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k == "USER_API_ID" or k == "API_ID":
                    api_id = v
                elif k == "USER_API_HASH" or k == "API_HASH":
                    api_hash = v

    return api_id, api_hash


def read_inbox():
    """Read outgoing commands from Hermes."""
    if not INBOX_FILE.exists():
        return []
    with open(INBOX_FILE) as f:
        lines = f.readlines()
    msgs = [json.loads(l) for l in lines if l.strip()]
    INBOX_FILE.write_text("")
    return msgs


async def main():
    api_id, api_hash = load_env()
    if not api_id or not api_hash:
        log.error("API_ID and API_HASH not found. Set them in ~/.hermes/.env")
        sys.exit(1)

    try:
        api_id = int(api_id)
    except ValueError:
        log.error(f"API_ID must be a number, got: {api_id}")
        sys.exit(1)

    client = TelegramClient(str(SESSION_FILE), api_id, api_hash)

    if len(sys.argv) > 1 and sys.argv[1] == "login":
        await client.start()
        me = await client.get_me()
        print(f"✅ Logged in as {me.first_name}")
        return

    # Run mode
    await client.start()
    me = await client.get_me()
    log.info(f"✅ User bridge started as {me.first_name} (@{me.username or 'no username'})")

    @client.on(events.NewMessage)
    async def handle_incoming(event):
        sender = await event.get_sender()
        if not sender or sender.id == (await client.get_me()).id:
            return
        chat = event.chat
        peer_str = chat.username or chat.title or str(chat.id)
        msg_data = {
            "from": peer_str,
            "from_id": chat.id,
            "text": event.raw_text,
            "timestamp": time.time(),
        }
        log.info(f"📩 From {peer_str}: {event.raw_text[:80]}")
        with open(INBOX_FILE, "a") as f:
            f.write(json.dumps(msg_data, ensure_ascii=False) + "\n")

    log.info("👂 Listening for messages...")

    async def outbox_poller():
        while True:
            try:
                msgs = read_inbox()
                for msg in msgs:
                    target = msg.get("to", "")
                    text = msg.get("text", "")
                    log.info(f"📤 Sending to {target}: {text[:80]}")
                    if target.startswith("@"):
                        entity = await client.get_entity(target[1:])
                    elif target.isdigit() or (target.startswith("-") and target[1:].isdigit()):
                        entity = await client.get_entity(int(target))
                    else:
                        log.warning(f"Unknown target: {target}")
                        continue
                    await client.send_message(entity, text)
                    log.info(f"✅ Sent to {target}")
            except Exception as e:
                log.error(f"Outbox poller error: {e}")
            await asyncio.sleep(2)

    await asyncio.gather(client.run_until_disconnected(), outbox_poller())


if __name__ == "__main__":
    asyncio.run(main())
