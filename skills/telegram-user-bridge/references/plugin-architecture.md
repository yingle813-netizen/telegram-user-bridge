# Hermes Plugin vs Standalone Bridge

This session migrated from a standalone daemon (user_bridge_v2.py / inbox-outbox JSON pattern) to a **native Hermes platform plugin**. Here's what changed.

## Why Plugin Approach Won

| Aspect | Standalone Bridge | Plugin (Current) |
|--------|------------------|-------------------|
| Message routing | JSON inbox/outbox files | Hermes message pipeline (same as bot) |
| Session management | Separate daemon | Gateway-managed lifecycle |
| Config | .env + script args | .env + plugin.yaml + env_enablement_fn |
| Reliability | Daemon could crash silently | Gateway reconnection watcher |
| User authorization | Custom whitelist | Hermes built-in allowlist |
| Cron integration | Manual cron job hermes cron trigger | Automatic platform dispatch |

## Plugin Architecture

```
~/.hermes/plugins/telegram_user/
├── plugin.yaml        # Metadata: name, kind, env vars, version
├── adapter.py         # Main adapter: register, connect, dispatch, send
└── __init__.py        # Just: from .adapter import register
```

### plugin.yaml

Defines:
- `name: telegram-user-platform`
- `kind: platform`
- Declares env vars: `TELEGRAM_USER_API_ID`, `TELEGRAM_USER_API_HASH`, `TELEGRAM_USER_PHONE`, `TELEGRAM_USER_SESSION_FILE`, `TELEGRAM_USER_HOME_CHANNEL`, `TELEGRAM_USER_ALLOWED_USERS`, `TELEGRAM_USER_ALLOW_ALL_USERS`

### adapter.py Structure

```python
# Constants
MAX_MESSAGE_LENGTH = 4096
LOGIN_CODE_TIMEOUT = 120
RECONNECT_DELAY = 5

class TelegramUserAdapter(BasePlatformAdapter):
    def __init__(self, config): ...
    async def connect(self): ...
    async def disconnect(self): ...
    async def send_message(self, message, **kwargs): ...
    async def listen(self): ...

def register(ctx):
    ctx.register_platform(
        name="telegram_user",
        label="Telegram User",
        adapter_factory=lambda cfg: TelegramUserAdapter(cfg),
        check_fn=check_requirements,
        validate_config=validate_config,
        env_enablement_fn=_env_enablement,
        ...
    )
```

## Critical Gotchas

### 1. validate_config MUST return bool

```python
# ❌ WRONG — empty list [] is falsy → create_adapter() rejects valid config
def validate_config(config) -> List[str]:
    errors = []
    if not extra.get("api_id"): errors.append("missing api_id")
    return errors  # [] → bool([]) = False → rejected!

# ✅ RIGHT
def validate_config(config) -> bool:
    ok = True
    if not extra.get("api_id"): ok = False
    return ok
```

### 2. env_enablement_fn returns flat dict

The return value's keys become `PlatformConfig.extra` entries. Do NOT nest under `{"extra": {...}}`.

```python
# ❌ WRONG
def _env_enablement():
    return {"extra": {"api_id": 123}, "home_channel": "..."}
    # → config.extra gets {"extra": {"api_id": 123}} instead of {"api_id": 123}

# ✅ RIGHT
def _env_enablement():
    return {"api_id": 123, "api_hash": "...", "phone": "...",
            "home_channel": {"chat_id": "-5112277895"}}
```

### 3. home_channel must be dict

In `_apply_env_overrides()`, the code does:
```python
home = seed.pop("home_channel", None)
if isinstance(home, dict) and home.get("chat_id"):
    config.platforms[platform].home_channel = ...
```

So `home_channel` must be `{"chat_id": "group_id_string"}` — not a plain string.

### 4. Plugin enablement

```bash
hermes plugins list                         # check if available
hermes plugins enable telegram-user-platform  # enable it
hermes gateway run --replace                # restart gateway
```

The plugin is auto-discovered by `discover_plugins()` during gateway startup, but telethon must be installed in the **gateway's venv**, not system Python:

```bash
/home/zhanshen/.hermes/hermes-agent/venv/bin/python3 -m pip install telethon
```

## Additional Implementation Details (discovered during live debugging)

### 5. Polling loop for incoming messages

After registering `events.NewMessage` in `connect()`, start an asyncio task:
```python
self._poll_task = asyncio.create_task(self._poll_loop())
```

The poll loop pings Telegram every 30s to keep the connection alive. Without this, `_on_new_message` never fires.

### 6. Session file state

Before sending a login code in `connect()`, always check:
```python
await self._client.connect()
if await self._client.is_user_authorized():
    return True  # skip login flow
```

A corrupt/invalid session file will cause `connect()` to block on the login queue and eventually hit gateway's 30s connect timeout (configured via `_PLATFORM_CONNECT_TIMEOUT_SECS_DEFAULT`). With a valid session, connect takes < 2s.

### 7. Login code flow (critical)

`send_code_request()` → `sign_in()` must happen in the **same `client.connect()` session**. The `phone_code_hash` that `sign_in` needs is returned by `send_code_request` and stored internally — if you disconnect and reconnect, it's lost and the code is rejected with `PhoneCodeInvalidError`.

Use a single script that accepts the code as CLI argument:
```
./telegram_login.py          # sends code request, stays connected
./telegram_login.py <CODE>   # same session: sign_in with code
```

### 8. 2FA handling

If `sign_in` raises `SessionPasswordNeededError`, read `TELEGRAM_USER_2FA_PASSWORD` from `os.environ` and call `client.sign_in(password=pw)`.

### 9. Env vars in adapter.__init__

The adapter reads env vars directly:
```python
self.api_id = int(os.getenv("TELEGRAM_USER_API_ID") or extra.get("api_id", 0))
```

Both `_env_enablement()` and direct env read work — env var takes priority via the `or` fallback.
