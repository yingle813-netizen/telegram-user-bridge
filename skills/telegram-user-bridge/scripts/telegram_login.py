#!/usr/bin/env python3
"""Telethon 一步登录：发验证码 + 登录（同一连接）

用法：
  python3 telegram_login.py           # 只发码，等待 code
  python3 telegram_login.py <CODE>    # 先发码再用 code 登录

注意：必须同一连接内完成发码+登录，不能断开重连。
"""
import os, sys, asyncio
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path.home() / ".hermes" / ".env")

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

api_id = int(os.environ["TELEGRAM_USER_API_ID"])
api_hash = os.environ["TELEGRAM_USER_API_HASH"]
phone = os.environ["TELEGRAM_USER_PHONE"]
session_path = os.path.expanduser("~/.hermes/telegram_user.session")
code = sys.argv[1] if len(sys.argv) > 1 else ""

async def main():
    client = TelegramClient(session_path, api_id, api_hash, timeout=30)
    await client.connect()
    await client.send_code_request(phone)

    if not code:
        print("验证码已发送。把新验证码发给我。")
        await client.disconnect()
        return

    print(f"验证中...")
    try:
        await client.sign_in(phone, code)
    except SessionPasswordNeededError:
        pw = os.environ.get("TELEGRAM_USER_2FA_PASSWORD", "")
        if pw:
            await client.sign_in(password=pw)
        else:
            print("需要 2FA 密码，请在 .env 设置 TELEGRAM_USER_2FA_PASSWORD")
            await client.disconnect()
            return
    me = await client.get_me()
    print(f"✓ 登录成功: {me.first_name} ({me.phone})")
    print(f"  Session: {session_path}")
    dialogs = await client.get_dialogs(limit=5)
    for d in dialogs:
        print(f"  对话: {d.name} (id={d.id})")
    await client.disconnect()

asyncio.run(main())
