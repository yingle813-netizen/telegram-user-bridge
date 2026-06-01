# Telegram User Login & Session Flow

## First-Time Login (One-shot)

The session file (`~/.hermes/telegram_user.session`) stores Telethon auth data including `phone_code_hash`. Once created, subsequent gateway restarts reuse it **without** needing to re-enter codes.

### Best Practice: Single-Connection Flow

```bash
cd ~/.hermes
# Step 1: connect + send_code_request (generates phone_code_hash in session)
python3 telegram_login.py
# Step 2: sign_in with code (MUST use same .session file, same Telethon client context)
python3 telegram_login.py <CODE>
```

⚠️ **CRITICAL**: Do NOT disconnect between send_code_request and sign_in. The `phone_code_hash` is stored in the Telethon client instance, not in the session file. Disconnecting loses it, and the code becomes invalid.

### Telethon Error: `PhoneCodeInvalidError`

This happens when:
1. The code was already consumed by a previous `sign_in` attempt
2. The `phone_code_hash` is stale (from a different connection)
3. Too much time passed between send_code_request and sign_in

**Fix**: Delete the stale session, send a fresh code request, use the new code immediately:
```bash
rm -f ~/.hermes/telegram_user.session*
python3 telegram_login.py   # fresh code request → get new code from phone
python3 telegram_login.py <NEW_CODE>
```

### Telethon Error: `You also need to provide a phone_code_hash.`

The session file exists but was created by a previous connection where `send_code_request` was called but `sign_in` never completed. Telethon needs the `phone_code_hash` from that original `SendCodeRequest` call, which was lost when the client disconnected.

**Fix**: Same as above — delete session, start fresh.

## 2FA Password

If the account has two-factor authentication, set in `.env`:
```
TELEGRAM_USER_2FA_PASSWORD=your_password_here
```

The login flow catches `SessionPasswordNeededError` and automatically retries with the password.

## Session Reuse

Once session is established (`~/.hermes/telegram_user.session`), the gateway adapter's `connect()` method calls `client.start()` which automatically checks `is_user_authorized()` — no code or password needed.

The session file is ~28KB and contains:
- Auth key pair
- Server salt
- Login state
- `phone_code_hash` (only during active login attempts)

## Known Session Issues

| Issue | Cause | Fix |
|-------|-------|-----|
| `database is locked` | Another process using same .session | Kill all Telethon processes (`pkill -f telethon`) |
| Stale session after phone number change | Session tied to old phone | Delete `.session*` and re-login |
| Session size grows over time | Cached dialogs/users | Safe to keep; ~30KB normally |
| `.session-journal` file | SQLite WAL mode artifact | Delete along with `.session` if cleaning up |
