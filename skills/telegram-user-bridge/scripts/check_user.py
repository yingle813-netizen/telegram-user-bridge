#!/usr/bin/env python3
"""
Check for new incoming messages from the personal account bridge.
Usage: python3 check_user.py
Output: JSON array of new messages (or empty array)
Also clears the inbox file after reading.
"""
import json
import sys
from pathlib import Path

INBOX = Path.home() / ".hermes" / "user_bridge_inbox.json"

if not INBOX.exists():
    print(json.dumps([]))
    sys.exit(0)

with open(INBOX, "r", encoding="utf-8") as f:
    lines = f.readlines()

with open(INBOX, "w", encoding="utf-8") as f:
    f.write("")

msgs = []
for line in lines:
    line = line.strip()
    if line:
        try:
            msgs.append(json.loads(line))
        except json.JSONDecodeError:
            pass

print(json.dumps(msgs, ensure_ascii=False, indent=2))
