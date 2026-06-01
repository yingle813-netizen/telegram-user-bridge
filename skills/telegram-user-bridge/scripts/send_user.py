#!/usr/bin/env python3
"""
Send a message via the personal account bridge (queue-based).
Usage: python3 send_user.py "@username" "Message text"
Does NOT conflict with a running bridge daemon.
"""
import json
import sys
import time
from pathlib import Path

OUTBOX = Path.home() / ".hermes" / "user_bridge_outbox.json"

if len(sys.argv) < 3:
    print("Usage: send_user.py @username \"message\"")
    sys.exit(1)

target = sys.argv[1]
text = sys.argv[2]

with open(OUTBOX, "a", encoding="utf-8") as f:
    f.write(json.dumps({
        "action": "send",
        "to": target,
        "text": text,
        "timestamp": time.time(),
    }, ensure_ascii=False) + "\n")

print(f"Queued: {target} <- {text[:60]}")
