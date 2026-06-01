#!/usr/bin/env python3
"""One-time Telegram login to create session file."""
import os, sys, asyncio
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path.home() / ".hermes" / ".env")

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

async def main():
    api_id = int(os.environ["TELEGRAM_USER_API_ID"])
    api_hash = os.environ["TELEGRAM_USER_API_HASH"]
    phone = os.environ["TELEGRAM_USER_PHONE"]
    code = sys.argv[1] if len(sys.argv) > 1 else input("Enter login code: ")

    session_path = os.path.expanduser("~/.hermes/telegram_user.session")
    # Remove stale session
    for f in [session_path, str(session_path) + ".session"]:
        if os.path.exists(f):
            os.remove(f)
            print(f"Removed {f}")

    client = TelegramClient(str(session_path), api_id, api_hash, timeout=30)
    await client.connect()

    if not await client.is_user_authorized():
        print("Sending code request...")
        await client.send_code_request(phone)
        print("Signing in with code...")
        try:
            await client.sign_in(phone, code)
        except SessionPasswordNeededError:
            pw = os.environ.get("TELEGRAM_USER_2FA_PASSWORD", "")
            if pw:
                await client.sign_in(password=pw)
            else:
                print("ERROR: 2FA password needed. Set TELEGRAM_USER_2FA_PASSWORD in .env")
                sys.exit(1)

    print(f"Authorized! Session saved to: {session_path}")
    me = await client.get_me()
    print(f"Logged in as: {me.first_name} (@{me.username or 'no username'}) phone: {me.phone}")

    dialogs = await client.get_dialogs(limit=5)
    print("\nRecent conversations:")
    for d in dialogs:
        print(f"  {d.name}: id={d.id}")

    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(main())
