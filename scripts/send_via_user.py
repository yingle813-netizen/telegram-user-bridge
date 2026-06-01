#!/usr/bin/env python3
"""Quick send a message using the existing session."""
import asyncio
import sys
from pathlib import Path

from telethon import TelegramClient

HERMES_DIR = Path.home() / ".hermes"
ENV_FILE = HERMES_DIR / ".env"

async def send(target, text):
    # Load credentials
    api_id = None
    api_hash = None
    if ENV_FILE.exists():
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k == "USER_API_ID":
                    api_id = int(v)
                elif k == "USER_API_HASH":
                    api_hash = v

    client = TelegramClient(str(HERMES_DIR / "telegram_user"), api_id, api_hash)
    await client.start()
    
    try:
        entity = await client.get_entity(target)
        await client.send_message(entity, text)
        print(f"✅ Sent to {target}")
    except Exception as e:
        print(f"❌ Failed: {e}")
    finally:
        await client.disconnect()

if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "@gaoze77"
    text = sys.argv[2] if len(sys.argv) > 2 else "សួស្តី! តើលោកនៅឯណា?"
    asyncio.run(send(target, text))
