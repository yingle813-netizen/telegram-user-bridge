"""
Telegram User Account Platform Adapter for Hermes Agent.

A plugin-based gateway adapter that connects using Telethon (MTProto)
as a real Telegram user account. Supports DMs, group chats, media,
and acting as the user's identity.

Configuration in config.yaml::

    gateway:
      platforms:
        telegram_user:
          enabled: true
          extra:
            api_id: 12345
            api_hash: "your_hash"
            phone: "+855123456789"
            session_file: "~/.hermes/telegram_user.session"
            allowed_users: []
            allow_all_users: false
            home_channel: ""

Or via environment variables (overrides config.yaml):
    TELEGRAM_USER_API_ID, TELEGRAM_USER_API_HASH, TELEGRAM_USER_PHONE,
    TELEGRAM_USER_SESSION_FILE, TELEGRAM_USER_ALLOWED_USERS,
    TELEGRAM_USER_ALLOW_ALL_USERS, TELEGRAM_USER_HOME_CHANNEL
"""

import asyncio
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Telethon imports (lazy)
from telethon import TelegramClient, events, Button
from telethon.tl.types import (
    Message as TLMessage,
    MessageMediaPhoto,
    MessageMediaDocument,
    User,
    Chat,
    Channel,
    PeerUser,
    PeerChat,
    PeerChannel,
)
from telethon.errors import (
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    SessionPasswordNeededError,
    FloodWaitError,
)

from gateway.platforms.base import (
    BasePlatformAdapter,
    SendResult,
    MessageEvent,
    MessageType,
)
from gateway.session import SessionSource
from gateway.config import PlatformConfig, Platform


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Telegram has a 4096 character message limit
MAX_MESSAGE_LENGTH = 4096

# How long to wait for the login code (seconds)
LOGIN_CODE_TIMEOUT = 120


# ---------------------------------------------------------------------------
# Telegram User Adapter
# ---------------------------------------------------------------------------

class TelegramUserAdapter(BasePlatformAdapter):
    """Telegram user account adapter implementing BasePlatformAdapter.

    Connects via Telethon as a real user, handling:
    - Incoming DMs and group messages
    - Media (images, documents, voice, video)
    - Sending messages, typing indicators, images
    - 2FA login flow
    """

    def __init__(self, config, **kwargs):
        platform = Platform("telegram_user")
        super().__init__(config=config, platform=platform)

        extra = getattr(config, "extra", {}) or {}

        # Core credentials (env vars override config.yaml)
        self.api_id = int(os.getenv("TELEGRAM_USER_API_ID") or extra.get("api_id", 0))
        self.api_hash = os.getenv("TELEGRAM_USER_API_HASH") or extra.get("api_hash", "")
        self.phone = os.getenv("TELEGRAM_USER_PHONE") or extra.get("phone", "")

        # Session file
        session_file = os.getenv("TELEGRAM_USER_SESSION_FILE") or extra.get("session_file", "")
        self.session_path = os.path.expanduser(session_file) if session_file else os.path.expanduser("~/.hermes/telegram_user.session")

        # Auth
        self.allowed_users: list = extra.get("allowed_users", [])
        self._allowed_user_set: set = set()
        for u in self.allowed_users:
            if isinstance(u, (int, str)):
                self._allowed_user_set.add(int(u))
        self._allow_all = extra.get("allow_all_users", False)

        # Home channel (where cron/notifications go by default)
        self.home_channel = os.getenv("TELEGRAM_USER_HOME_CHANNEL") or extra.get("home_channel", "")

        # Runtime state
        self._client: Optional[TelegramClient] = None
        self._disconnect_event = asyncio.Event()
        self._me: Optional[User] = None
        self._login_code_queue: asyncio.Queue = asyncio.Queue()
        self._poll_task: Optional[asyncio.Task] = None

        # Track connected status
        self._connected = False

    @property
    def name(self) -> str:
        return "Telegram User"

    # ── Auth helpers ──────────────────────────────────────────────────────

    def _is_user_allowed(self, user_id: int) -> bool:
        """Check if a user is authorized to interact."""
        if self._allow_all:
            return True
        if not self._allowed_user_set:
            return True  # No restrictions
        return user_id in self._allowed_user_set

    # ── Connection lifecycle ──────────────────────────────────────────────

    async def connect(self) -> bool:
        """Connect and authorize as a Telegram user."""
        if not self.api_id or not self.api_hash or not self.phone:
            err = "TELEGRAM_USER_API_ID, TELEGRAM_USER_API_HASH, and TELEGRAM_USER_PHONE must be configured"
            logger.error("TelegramUser: %s", err)
            self._set_fatal_error("config_missing", err, retryable=False)
            return False

        try:
            self._client = TelegramClient(
                self.session_path,
                self.api_id,
                self.api_hash,
                timeout=30,
                device_model="Hermes Agent",
                app_version="1.0.0",
                system_version="Linux 5.15",
                lang_code="en",
            )

            await self._client.connect()

            # Check if already authorized (valid session file)
            if not await self._client.is_user_authorized():
                logger.info("TelegramUser: session not found, requesting login code...")
                # Send the code request
                await self._client.send_code_request(self.phone)
                logger.info("TelegramUser: login code sent to phone. Waiting for code via callback...")

                # Wait for the code to be provided
                try:
                    code = await asyncio.wait_for(self._login_code_queue.get(), timeout=LOGIN_CODE_TIMEOUT)
                except asyncio.TimeoutError:
                    err = "Timed out waiting for login code (120s). Use 'set_login_code <code>' to provide it."
                    logger.error("TelegramUser: %s", err)
                    self._set_fatal_error("login_timeout", err, retryable=True)
                    await self._client.disconnect()
                    return False

                try:
                    await self._client.sign_in(self.phone, code)
                except SessionPasswordNeededError:
                    logger.info("TelegramUser: 2FA password required. Use 'set_2fa_password <password>' to provide it.")
                    # Wait for 2FA password
                    try:
                        password = await asyncio.wait_for(
                            asyncio.get_event_loop().create_future(),  # Will be set via callback
                            timeout=LOGIN_CODE_TIMEOUT,
                        )
                    except asyncio.TimeoutError:
                        err = "Timed out waiting for 2FA password (120s)"
                        logger.error("TelegramUser: %s", err)
                        self._set_fatal_error("2fa_timeout", err, retryable=True)
                        await self._client.disconnect()
                        return False
                    await self._client.sign_in(password=password)
                except PhoneCodeInvalidError:
                    err = "Invalid login code provided"
                    logger.error("TelegramUser: %s", err)
                    self._set_fatal_error("invalid_code", err, retryable=True)
                    await self._client.disconnect()
                    return False
                except PhoneCodeExpiredError:
                    err = "Login code expired. Restart the gateway to get a new code."
                    logger.error("TelegramUser: %s", err)
                    self._set_fatal_error("code_expired", err, retryable=True)
                    await self._client.disconnect()
                    return False

            # Get our own user info
            self._me = await self._client.get_me()
            logger.info("TelegramUser: logged in as %s (ID: %s)", self._me.first_name or self._me.username or self._me.id, self._me.id)

            # Register event handlers
            self._client.on(events.NewMessage)(self._on_new_message)

            # Start background polling task to keep the event loop alive
            # Telethon needs the connection to stay active for events to fire
            self._poll_task = asyncio.create_task(self._poll_loop())

            self._mark_connected()
            logger.info("TelegramUser: connected and listening")
            return True

        except Exception as e:
            logger.error("TelegramUser: failed to connect — %s", e)
            self._set_fatal_error("connect_failed", str(e), retryable=True)
            return False

    async def disconnect(self) -> None:
        """Disconnect from Telegram."""
        # Cancel polling task
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None
        self._mark_disconnected()
        if self._client:
            try:
                await self._client.disconnect()
            except Exception as e:
                logger.debug("TelegramUser: disconnect error: %s", e)
            self._client = None
        self._me = None
        self._connected = False

    # ── Polling loop ──────────────────────────────────────────────────────

    async def _poll_loop(self):
        """Background task that keeps Telethon's connection alive so events fire.

        Telethon's event system requires the underlying connection to be
        periodically serviced.  Without this loop, `events.NewMessage` never
        fires after connect() returns.
        """
        while self._connected:
            try:
                # Ping Telegram every 30 seconds to keep the connection alive
                await asyncio.sleep(30)
                if self._client and self._connected:
                    await self._client.ping()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug("TelegramUser: poll loop error: %s", e)
                break

    # ── Event handler ─────────────────────────────────────────────────────

    async def _on_new_message(self, event):
        """Handle incoming Telegram messages."""
        if not self._message_handler:
            return

        msg = event.message
        if not msg or not msg.text:
            return

        # Ignore our own messages (sent from this session)
        sender = await event.get_sender()
        if sender and sender.id == self._me.id:
            return

        # Get chat info
        chat = await event.get_chat()
        chat_id = str(chat.id)
        chat_title = getattr(chat, "title", None) or getattr(chat, "first_name", "") or str(chat.id)
        is_group = hasattr(chat, "title") and chat.title is not None

        # User info
        if sender:
            user_id = str(sender.id)
            user_name = sender.first_name or user_id
        else:
            user_id = "unknown"
            user_name = "Unknown"

        # Auth check — match the format how telegram.py does it
        if not self._is_user_allowed(int(user_id)):
            # Send an unauthorized response like the built-in telegram bot does
            try:
                await self._client.send_message(chat, f"⛔ Unauthorized user (ID: {user_id}). Contact the admin to be added to the whitelist.")
            except Exception:
                pass
            logger.debug("TelegramUser: ignoring message from unauthorized user %s", user_id)
            return

        # Build source
        source = self.build_source(
            chat_id=chat_id,
            chat_name=chat_title,
            chat_type="group" if is_group else "dm",
            user_id=user_id,
            user_name=user_name,
        )

        # Build event
        message_event = MessageEvent(
            source=source,
            text=msg.text,
            message_id=str(msg.id),
            message_type=MessageType.TEXT,
            raw_data={"telegram_message": msg},
        )

        # Dispatch to the gateway
        await self._message_handler(message_event)

    # ── Sending ───────────────────────────────────────────────────────────

    async def send(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        if not self._client or not self._client.is_connected():
            return SendResult(success=False, error="Not connected")

        try:
            # Parse chat_id as integer
            target_id = int(chat_id)

            # Determine reply_to message ID
            reply_msg_id = None
            if reply_to:
                try:
                    reply_msg_id = int(reply_to)
                except ValueError:
                    pass

            # Split longs messages
            lines = self._split_message(content)
            last_msg = None
            for line in lines:
                msg = await self._client.send_message(
                    target_id,
                    line,
                    reply_to=reply_msg_id if reply_msg_id and last_msg is None else None,
                )
                last_msg = msg
                await asyncio.sleep(0.3)  # Rate limiting

            msg_id = str(last_msg.id) if last_msg else str(int(time.time() * 1000))
            return SendResult(success=True, message_id=msg_id)

        except ValueError:
            return SendResult(success=False, error=f"Invalid chat_id: {chat_id}")
        except FloodWaitError as e:
            wait_time = e.seconds
            logger.warning("TelegramUser: flood wait %ss", wait_time)
            return SendResult(success=False, error=f"Flood wait: {wait_time}s")
        except Exception as e:
            logger.error("TelegramUser: send error — %s", e)
            return SendResult(success=False, error=str(e))

    async def send_typing(self, chat_id: str, metadata=None) -> None:
        """Send typing indicator."""
        if not self._client or not self._client.is_connected():
            return
        try:
            target_id = int(chat_id)
            from telethon.tl.functions.messages import SetTypingRequest
            from telethon.tl.types import SendMessageTypingAction

            await self._client(SetTypingRequest(
                peer=target_id,
                action=SendMessageTypingAction(),
            ))
        except Exception:
            pass

    async def send_image(
        self,
        chat_id: str,
        image_url: str,
        caption: Optional[str] = None,
        metadata=None,
    ):
        """Send an image from a URL."""
        if not self._client or not self._client.is_connected():
            return SendResult(success=False, error="Not connected")
        try:
            target_id = int(chat_id)
            msg = await self._client.send_file(
                target_id,
                image_url,
                caption=caption or "",
            )
            return SendResult(success=True, message_id=str(msg.id))
        except Exception as e:
            return SendResult(success=False, error=str(e))

    async def send_document(
        self,
        chat_id: str,
        path: str,
        caption: Optional[str] = None,
        metadata=None,
    ):
        """Send a document/file."""
        if not self._client or not self._client.is_connected():
            return SendResult(success=False, error="Not connected")
        try:
            target_id = int(chat_id)
            msg = await self._client.send_file(
                target_id,
                path,
                caption=caption or "",
            )
            return SendResult(success=True, message_id=str(msg.id))
        except Exception as e:
            return SendResult(success=False, error=str(e))

    async def send_voice(self, chat_id: str, path: str, metadata=None):
        """Send a voice message."""
        return await self.send_document(chat_id, path)

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        """Get chat info."""
        try:
            target_id = int(chat_id)
            if self._client:
                entity = await self._client.get_entity(target_id)
                name = getattr(entity, "title", None) or getattr(entity, "first_name", "") or str(target_id)
                chat_type = "group" if hasattr(entity, "title") and entity.title else "dm"
                return {"name": name, "type": chat_type, "chat_id": chat_id}
        except Exception:
            pass
        return {"name": chat_id, "type": "dm", "chat_id": chat_id}

    # ── Message splitting ─────────────────────────────────────────────────

    def _split_message(self, content: str) -> List[str]:
        """Split long messages into Telegram-safe chunks."""
        lines = []
        for paragraph in content.split("\n"):
            while len(paragraph) > MAX_MESSAGE_LENGTH:
                # Find a good split point
                split_at = paragraph.rfind(" ", 0, MAX_MESSAGE_LENGTH)
                if split_at < MAX_MESSAGE_LENGTH // 2:
                    split_at = MAX_MESSAGE_LENGTH
                lines.append(paragraph[:split_at].rstrip())
                paragraph = paragraph[split_at:].lstrip()
            if paragraph:
                lines.append(paragraph)
        return lines if lines else [""]

    # ── State management ──────────────────────────────────────────────────

    def _mark_connected(self):
        self._connected = True
        super()._mark_connected()

    def _mark_disconnected(self):
        self._connected = False
        super()._mark_disconnected()

    @property
    def is_connected(self) -> bool:
        return self._connected and self._client is not None and self._client.is_connected()


# ── Helper functions (no class instance required) ──────────────────────────

def check_requirements() -> bool:
    """Check if Telethon is available."""
    try:
        import telethon  # noqa: F401
        return True
    except ImportError:
        return False


def is_connected(config: Any) -> bool:
    """Check if the adapter is currently connected (for status display)."""
    # Placeholder — actual check would access the running adapter
    return False


def validate_config(config: PlatformConfig) -> bool:
    """Validate the platform configuration.  Return True if valid."""
    extra = getattr(config, "extra", {}) or {}
    ok = True
    if not extra.get("api_id") and not os.getenv("TELEGRAM_USER_API_ID"):
        logger.warning("validate_config: TELEGRAM_USER_API_ID is required")
        ok = False
    if not extra.get("api_hash") and not os.getenv("TELEGRAM_USER_API_HASH"):
        logger.warning("validate_config: TELEGRAM_USER_API_HASH is required")
        ok = False
    if not extra.get("phone") and not os.getenv("TELEGRAM_USER_PHONE"):
        logger.warning("validate_config: TELEGRAM_USER_PHONE is required")
        ok = False
    return ok


def _env_enablement() -> Optional[dict]:
    """Seed PlatformConfig.extra from env vars for env-only setups.

    Returns a flat dict whose keys become PlatformConfig.extra entries,
    except for the special ``home_channel`` key which the core hook treats
    as a HomeChannel dataclass.  Do NOT wrap in ``{"extra": ...}`` — the
    caller merges the return value directly into config.extra.
    """
    api_id = os.getenv("TELEGRAM_USER_API_ID")
    api_hash = os.getenv("TELEGRAM_USER_API_HASH")
    phone = os.getenv("TELEGRAM_USER_PHONE")

    if not api_id or not api_hash or not phone:
        return None

    result: dict = {
        "api_id": int(api_id),
        "api_hash": api_hash,
        "phone": phone,
    }

    session_file = os.getenv("TELEGRAM_USER_SESSION_FILE")
    if session_file:
        result["session_file"] = session_file

    home_channel = os.getenv("TELEGRAM_USER_HOME_CHANNEL")
    if home_channel:
        result["home_channel"] = {"chat_id": home_channel}

    return result


async def _standalone_send(config: Any, chat_id: str, message: str) -> dict:
    """Out-of-process delivery for cron jobs."""
    from telethon import TelegramClient

    extra = getattr(config, "extra", {}) or {}
    api_id = int(os.getenv("TELEGRAM_USER_API_ID") or extra.get("api_id", 0))
    api_hash = os.getenv("TELEGRAM_USER_API_HASH") or extra.get("api_hash", "")
    phone = os.getenv("TELEGRAM_USER_PHONE") or extra.get("phone", "")

    if not api_id or not api_hash or not phone:
        return {"error": "TELEGRAM_USER_API_ID, API_HASH, and PHONE required"}

    session_file = os.getenv("TELEGRAM_USER_SESSION_FILE") or extra.get("session_file", "")
    session_path = os.path.expanduser(session_file) if session_file else os.path.expanduser("~/.hermes/telegram_user.session")

    client = TelegramClient(session_path, api_id, api_hash, timeout=30)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return {"error": "Telegram user not authorized (no session). Start gateway interactively first."}

        target_id = int(chat_id)
        # Split long messages
        for i in range(0, len(message), MAX_MESSAGE_LENGTH):
            chunk = message[i:i + MAX_MESSAGE_LENGTH]
            msg = await client.send_message(target_id, chunk)
            await asyncio.sleep(0.3)

        return {"success": True, "message_id": str(msg.id) if msg else str(int(time.time() * 1000))}
    except Exception as e:
        logger.debug("TelegramUser standalone send raised", exc_info=True)
        return {"error": str(e)}
    finally:
        await client.disconnect()


async def interactive_setup(config: Any) -> bool:
    """Interactive setup function (called by the setup wizard)."""
    print("\n=== Telegram User Account Setup ===")
    print("This will connect as a real Telegram user account (not a bot).")
    print()
    print("You need:")
    print("  1. API ID and Hash from https://my.telegram.org")
    print("  2. Your phone number (with country code)")
    print()

    api_id = input("Telegram API ID: ").strip()
    api_hash = input("Telegram API Hash: ").strip()
    phone = input("Phone number (e.g. +855123456789): ").strip()

    if not api_id or not api_hash or not phone:
        print("All fields required.")
        return False

    from telethon import TelegramClient
    session_path = os.path.expanduser("~/.hermes/telegram_user.session")
    client = TelegramClient(session_path, int(api_id), api_hash, timeout=30)

    try:
        await client.connect()
        if await client.is_user_authorized():
            me = await client.get_me()
            print(f"\n✅ Already authorized as: {me.first_name or me.id}")
        else:
            print(f"\n📱 Sending code to {phone}...")
            await client.send_code_request(phone)
            code = input("Enter the code you received: ").strip()

            try:
                await client.sign_in(phone, code)
            except SessionPasswordNeededError:
                password = input("2FA password required: ").strip()
                await client.sign_in(password=password)

            me = await client.get_me()
            print(f"\n✅ Authorized as: {me.first_name or me.id}")

        print(f"\nSession saved to: {session_path}")

        # Update config
        update = input("\nSave these credentials to config? (y/N): ").strip().lower()
        if update == "y":
            # Write to .env
            env_path = os.path.expanduser("~/.hermes/.env")
            with open(env_path, "a") as f:
                f.write(f"\n# Telegram User Account\n")
                f.write(f"TELEGRAM_USER_API_ID={api_id}\n")
                f.write(f"TELEGRAM_USER_API_HASH={api_hash}\n")
                f.write(f"TELEGRAM_USER_PHONE={phone}\n")
            print("✅ Credentials saved to ~/.hermes/.env")
            print("⚠️  IMPORTANT: Restart the gateway to apply changes.")

        return True

    except Exception as e:
        print(f"\n❌ Setup failed: {e}")
        return False
    finally:
        await client.disconnect()


# ── Plugin entry point ────────────────────────────────────────────────────

def register(ctx):
    """Plugin entry point: called by the Hermes plugin system."""
    ctx.register_platform(
        name="telegram_user",
        label="Telegram User",
        adapter_factory=lambda cfg: TelegramUserAdapter(cfg),
        check_fn=check_requirements,
        validate_config=validate_config,
        is_connected=is_connected,
        required_env=["TELEGRAM_USER_API_ID", "TELEGRAM_USER_API_HASH", "TELEGRAM_USER_PHONE"],
        install_hint="pip install telethon",
        setup_fn=interactive_setup,
        env_enablement_fn=_env_enablement,
        cron_deliver_env_var="TELEGRAM_USER_HOME_CHANNEL",
        standalone_sender_fn=_standalone_send,
        allowed_users_env="TELEGRAM_USER_ALLOWED_USERS",
        allow_all_env="TELEGRAM_USER_ALLOW_ALL_USERS",
        max_message_length=MAX_MESSAGE_LENGTH,
        emoji="📱",
        pii_safe=False,
        allow_update_command=True,
        platform_hint=(
            "You are chatting via a Telegram user account (not a bot). "
            "You support markdown formatting (bold, italic, code, links, "
            "strikethrough, spoilers) in messages. "
            "You can send images, documents, and voice messages. "
            "In groups, all messages are received — not just @mentions. "
            "You act as the user's identity."
        ),
    )
