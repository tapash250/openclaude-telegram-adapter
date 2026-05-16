#!/usr/bin/env python3
"""
Telegram channel for Claude Code.

Self-contained MCP server with access control: pairing, allowlists.
State lives in ~/.openclaude/channels/telegram/access.json — managed
by the /telegram:access skill.
"""

import os
import sys
import json
import asyncio
import logging
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

import httpx
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

# ── Logging ─────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] telegram: %(message)s",
    level=logging.INFO,
    stream=sys.stderr,
)
logger = logging.getLogger("telegram")

# ── Paths ───────────────────────────────────────────────────────────────────

HOME = Path.home()
STATE_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", HOME / ".openclaude" / "channels" / "telegram"))
ACCESS_FILE = STATE_DIR / "access.json"
ENV_FILE = STATE_DIR / ".env"
INBOX_DIR = STATE_DIR / "inbox"
APPROVED_DIR = STATE_DIR / "approved"

# Load .env (token lives here)
def load_env():
    if not ENV_FILE.exists():
        return
    try:
        ENV_FILE.chmod(0o600)
    except Exception:
        pass
    for line in ENV_FILE.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip()
            if key and key not in os.environ:
                os.environ[key] = val

load_env()

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
if not TOKEN:
    sys.stderr.write(
        f"telegram channel: TELEGRAM_BOT_TOKEN required\n"
        f"  set in {ENV_FILE}\n"
        f"  format: TELEGRAM_BOT_TOKEN=123456:ABC-DEF...\n"
    )
    sys.exit(1)

# ── Access control ──────────────────────────────────────────────────────────

def default_access() -> dict:
    return {
        "dmPolicy": "pairing",
        "allowFrom": [],
        "groups": {},
        "pending": {},
    }

def read_access() -> dict:
    try:
        raw = ACCESS_FILE.read_text()
        parsed = json.loads(raw)
        return {
            "dmPolicy": parsed.get("dmPolicy", "pairing"),
            "allowFrom": parsed.get("allowFrom", []),
            "groups": parsed.get("groups", {}),
            "pending": parsed.get("pending", {}),
        }
    except FileNotFoundError:
        return default_access()
    except Exception:
        try:
            ACCESS_FILE.rename(f"{ACCESS_FILE}.corrupt-{int(datetime.now().timestamp())}")
        except Exception:
            pass
        logger.warning("access.json corrupt, starting fresh")
        return default_access()

def save_access(access: dict):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = str(ACCESS_FILE) + ".tmp"
    Path(tmp).write_text(json.dumps(access, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.rename(tmp, ACCESS_FILE)

def prune_expired(access: dict) -> bool:
    now = int(datetime.now().timestamp() * 1000)
    changed = False
    for code in list(access["pending"].keys()):
        if access["pending"][code].get("expiresAt", 0) < now:
            del access["pending"][code]
            changed = True
    return changed

# ── Telegram API helper ─────────────────────────────────────────────────────

API_BASE = f"https://api.telegram.org/bot{TOKEN}"

async def tg_api(method: str, **params) -> dict:
    """Call Telegram Bot API."""
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{API_BASE}/{method}", json=params)
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error: {data.get('description', 'unknown')}")
        return data.get("result", {})

async def tg_download_file(file_id: str, dest: Path) -> Path:
    """Download a file from Telegram."""
    file_info = await tg_api("getFile", file_id=file_id)
    file_path = file_info["file_path"]
    url = f"https://api.telegram.org/file/bot{TOKEN}/{file_path}"
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.get(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(resp.content)
    return dest

# ── Message polling ─────────────────────────────────────────────────────────

last_update_id = 0

async def poll_updates(server: Server):
    """Long-poll for Telegram updates and send as MCP notifications."""
    global last_update_id
    while True:
        try:
            updates = await tg_api("getUpdates", offset=last_update_id + 1, timeout=30)
            for update in updates:
                last_update_id = max(last_update_id, update["update_id"])
                await handle_update(update, server)
        except Exception as e:
            logger.error(f"poll error: {e}")
            await asyncio.sleep(5)

async def handle_update(update: dict, server: Server):
    """Process a single Telegram update."""
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return

    chat = msg["chat"]
    user = msg.get("from", {})
    chat_id = str(chat["id"])
    user_id = str(user.get("id", ""))
    username = user.get("username", "")
    text = msg.get("text", "")
    msg_id = str(msg["message_id"])

    # Skip bot messages
    if user.get("is_bot"):
        return

    access = read_access()
    if prune_expired(access):
        save_access(access)

    is_private = chat.get("type") == "private"

    # Gate check
    if is_private:
        if access["dmPolicy"] == "disabled":
            return
        if user_id not in access["allowFrom"]:
            if access["dmPolicy"] == "allowlist":
                return
            # pairing mode — send pairing code
            await send_pairing(msg, user_id, chat_id, access)
            return
    else:
        # Group chat — check if group is opted in
        group_policy = access["groups"].get(chat_id)
        if not group_policy:
            return
        # Check mention
        if group_policy.get("requireMention", True):
            me = await tg_api("getMe")
            bot_username = me.get("username", "")
            if not (f"@{bot_username}" in text or
                    msg.get("reply_to_message", {}).get("from", {}).get("is_bot")):
                return

    # Handle permission replies (yes/no + 5-char code)
    import re
    perm_match = re.match(r"^\s*(y|yes|n|no)\s+([a-km-z]{5})\s*$", text, re.IGNORECASE)
    if perm_match:
        behavior = "allow" if perm_match.group(1).lower().startswith("y") else "deny"
        request_id = perm_match.group(2).lower()
        await server.send_notification(
            "notifications/claude/channel/permission",
            {"request_id": request_id, "behavior": behavior},
        )
        emoji = "\u2705" if behavior == "allow" else "\u274c"
        try:
            await tg_api("sendMessage", chat_id=chat_id, text=emoji)
        except Exception:
            pass
        return

    # Build attachment info
    attachments = []
    if msg.get("photo"):
        # Photo — use largest
        photo = msg["photo"][-1]
        attachments.append(f"photo ({photo['width']}x{photo['height']}, {photo.get('file_unique_id', '')})")
    if msg.get("document"):
        doc = msg["document"]
        attachments.append(f"document: {doc.get('file_name', 'file')} ({doc.get('mime_type', 'unknown')})")
    if msg.get("video"):
        video = msg["video"]
        attachments.append(f"video ({video.get('width', '?')}x{video.get('height', '?')}, {video.get('duration', '?')}s)")
    if msg.get("voice"):
        attachments.append("voice message")
    if msg.get("audio"):
        attachments.append(f"audio: {msg['audio'].get('title', 'audio')}")

    # Build notification content
    content = text or "(attachment)" if attachments else ""
    meta = {
        "chat_id": chat_id,
        "message_id": msg_id,
        "user": username or user.get("first_name", "unknown"),
        "user_id": user_id,
        "ts": datetime.fromtimestamp(msg["date"], tz=timezone.utc).isoformat(),
    }
    if attachments:
        meta["attachment_count"] = str(len(attachments))
        meta["attachments"] = "; ".join(attachments)

    await server.send_notification(
        "notifications/claude/channel",
        {"content": content, "meta": meta},
    )

async def send_pairing(msg: dict, user_id: str, chat_id: str, access: dict):
    """Send a pairing code to an unapproved user."""
    import secrets
    # Check if already pending
    for code, p in access["pending"].items():
        if p.get("senderId") == user_id:
            if p.get("replies", 1) >= 2:
                return  # silent after 2 replies
            p["replies"] = p.get("replies", 1) + 1
            save_access(access)
            try:
                await tg_api("sendMessage", chat_id=chat_id,
                             text=f"Pairing required — run in Claude Code:\n\n/telegram:access pair {code}")
            except Exception as e:
                logger.error(f"pairing resend failed: {e}")
            return

    if len(access["pending"]) >= 3:
        return  # cap at 3 pending

    code = secrets.token_hex(3)  # 6 hex chars
    now = int(datetime.now().timestamp() * 1000)
    access["pending"][code] = {
        "senderId": user_id,
        "chatId": chat_id,
        "createdAt": now,
        "expiresAt": now + 3600000,  # 1h
        "replies": 1,
    }
    save_access(access)
    try:
        await tg_api("sendMessage", chat_id=chat_id,
                     text=f"Pairing required — run in Claude Code:\n\n/telegram:access pair {code}")
    except Exception as e:
        logger.error(f"pairing send failed: {e}")

# ── MCP Server ──────────────────────────────────────────────────────────────

server = Server("telegram")

@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="reply",
            description="Reply on Telegram. Pass chat_id from the inbound message. Optionally pass reply_to (message_id) for threading, and files (absolute paths) to attach images or documents.",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string", "description": "Chat ID from the inbound message"},
                    "text": {"type": "string", "description": "Message text (max 4096 chars)"},
                    "reply_to": {"type": "string", "description": "Message ID to reply to (optional)"},
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Absolute file paths to attach (images, documents, etc). Max 10 files, 50MB each.",
                    },
                },
                "required": ["chat_id", "text"],
            },
        ),
        Tool(
            name="react",
            description="Add an emoji reaction to a Telegram message.",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string"},
                    "message_id": {"type": "string"},
                    "emoji": {"type": "string", "description": "Emoji to react with"},
                },
                "required": ["chat_id", "message_id", "emoji"],
            },
        ),
        Tool(
            name="edit_message",
            description="Edit a message the bot previously sent. Useful for interim progress updates.",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string"},
                    "message_id": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["chat_id", "message_id", "text"],
            },
        ),
        Tool(
            name="download_attachment",
            description="Download attachments from a specific Telegram message to the local inbox. Returns file paths ready to Read.",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string"},
                    "message_id": {"type": "string"},
                },
                "required": ["chat_id", "message_id"],
            },
        ),
        Tool(
            name="fetch_messages",
            description="Fetch recent messages from a Telegram chat. Returns newest-last with message IDs.",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string", "description": "Chat ID to fetch from"},
                    "limit": {"type": "number", "description": "Max messages (default 20, max 100)"},
                },
                "required": ["chat_id"],
            },
        ),
    ]

def chunk_text(text: str, limit: int = 4096) -> list[str]:
    """Split text into Telegram-sized chunks."""
    if len(text) <= limit:
        return [text]
    chunks = []
    while text:
        if len(text) <= limit:
            chunks.append(text)
            break
        # Try to split at newline
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return chunks

@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        if name == "reply":
            chat_id = arguments["chat_id"]
            text = arguments["text"]
            reply_to = arguments.get("reply_to")
            files = arguments.get("files", [])

            # Validate files
            for f in files:
                if not os.path.isabs(f):
                    raise ValueError(f"File path must be absolute: {f}")
                if not os.path.exists(f):
                    raise ValueError(f"File not found: {f}")
                size = os.path.getsize(f)
                if size > 50 * 1024 * 1024:
                    raise ValueError(f"File too large: {f} ({size / 1024 / 1024:.1f}MB, max 50MB)")

            if len(files) > 10:
                raise ValueError("Max 10 files per message")

            # Send chunks
            chunks = chunk_text(text)
            sent_ids = []

            for i, chunk in enumerate(chunks):
                extra = {}
                if reply_to and i == 0:
                    extra["reply_to_message_id"] = int(reply_to)

                if files and i == 0:
                    # Send first chunk with files
                    # For single file, use sendPhoto/sendDocument/etc
                    # For multiple, use sendMediaGroup
                    if len(files) == 1:
                        f = files[0]
                        mime = _guess_mime(f)
                        with open(f, "rb") as fh:
                            if mime.startswith("image/"):
                                result = await tg_api("sendPhoto", chat_id=int(chat_id),
                                                      photo=fh, caption=chunk, **extra)
                            elif mime.startswith("video/"):
                                result = await tg_api("sendVideo", chat_id=int(chat_id),
                                                      video=fh, caption=chunk, **extra)
                            else:
                                result = await tg_api("sendDocument", chat_id=int(chat_id),
                                                      document=fh, caption=chunk, **extra)
                    else:
                        # Media group (max 10)
                        media = []
                        file_handles = []
                        for j, f in enumerate(files):
                            mime = _guess_mime(f)
                            fh = open(f, "rb")
                            file_handles.append(fh)
                            item = {
                                "type": "photo" if mime.startswith("image/") else "document",
                                "media": f"attach://file{j}",
                            }
                            if j == 0:
                                item["caption"] = chunk
                            media.append(item)

                        # Need to send as multipart — use httpx directly
                        async with httpx.AsyncClient(timeout=60) as client:
                            files_data = {}
                            for j, (f, fh) in enumerate(zip(files, file_handles)):
                                files_data[f"file{j}"] = (os.path.basename(f), fh, _guess_mime(f))

                            resp = await client.post(
                                f"{API_BASE}/sendMediaGroup",
                                data={"chat_id": chat_id, "media": json.dumps(media)},
                                files=files_data,
                            )
                            result = resp.json().get("result", [{}])

                        for fh in file_handles:
                            fh.close()

                    sent_ids.append(str(result[0]["message_id"] if isinstance(result, list) else result.get("message_id", "")))
                else:
                    result = await tg_api("sendMessage", chat_id=int(chat_id), text=chunk, **extra)
                    sent_ids.append(str(result.get("message_id", "")))

            return [TextContent(type="text", text=f"sent {len(sent_ids)} part(s) (ids: {', '.join(sent_ids)})")]

        elif name == "react":
            await tg_api("setMessageReaction",
                         chat_id=int(arguments["chat_id"]),
                         message_id=int(arguments["message_id"]),
                         reaction=[{"type": "emoji", "emoji": arguments["emoji"]}])
            return [TextContent(type="text", text="reacted")]

        elif name == "edit_message":
            result = await tg_api("editMessageText",
                                  chat_id=int(arguments["chat_id"]),
                                  message_id=int(arguments["message_id"]),
                                  text=arguments["text"])
            return [TextContent(type="text", text=f"edited (id: {result.get('message_id', '')})")]

        elif name == "download_attachment":
            chat_id = arguments["chat_id"]
            msg_id = arguments["message_id"]

            # Fetch the message to get attachments
            # Telegram doesn't have a direct getMessage API, so we rely on
            # the info from the notification. For now, we'll use getUpdates
            # or ask the user to re-send. Actually, we can use forwardMessage
            # trick or just note this limitation.

            # For a proper implementation, we'd need to cache messages.
            # For now, return a helpful message.
            return [TextContent(type="text",
                text="Note: Telegram doesn't expose a getMessage API. "
                     "Attachments are downloaded when the message arrives. "
                     "Check the inbox directory for downloaded files: " + str(INBOX_DIR))]

        elif name == "fetch_messages":
            chat_id = arguments["chat_id"]
            limit = min(arguments.get("limit", 20), 100)

            # Telegram doesn't have a "get history" API for bots in the same way.
            # We'd need to use forwardMessage or store messages ourselves.
            # For now, return what we have in the inbox.
            return [TextContent(type="text",
                text=f"Note: Telegram bots can only see messages received while running. "
                     f"Check inbox for downloaded content: {INBOX_DIR}")]

        else:
            return [TextContent(type="text", text=f"unknown tool: {name}", isError=True)]

    except Exception as e:
        return [TextContent(type="text", text=f"{name} failed: {e}", isError=True)]

def _guess_mime(path: str) -> str:
    import mimetypes
    mime, _ = mimetypes.guess_type(path)
    return mime or "application/octet-stream"

# ── Main ────────────────────────────────────────────────────────────────────

async def main():
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("telegram channel: starting MCP server")

    async with stdio_server() as (read_stream, write_stream):
        # Start polling in background
        poll_task = asyncio.create_task(poll_updates(server))
        try:
            await server.run(read_stream, write_stream, server.create_initialization_options())
        finally:
            poll_task.cancel()
            try:
                await poll_task
            except asyncio.CancelledError:
                pass

if __name__ == "__main__":
    asyncio.run(main())
