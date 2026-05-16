# OpenClaude Telegram Adapter

A Telegram channel plugin for [OpenClaude](https://github.com/Gitlawb/openclaude). Chat with Claude through Telegram with full access control — pairing codes, allowlists, and group chat support.

## Install

```bash
git clone https://github.com/tapash250/openclaude-telegram-adapter.git
cd openclaude-telegram-adapter
bash setup.sh
```

This copies the plugin to `~/.openclaude/plugins/openclaude-telegram-adapter/` and installs dependencies.

## Configure

1. Start OpenClaude (or run `/reload-plugins` if already running)
2. Get a bot token from [@BotFather](https://t.me/BotFather) on Telegram
3. Save it:
   ```
   /telegram:configure <your-bot-token>
   ```
4. DM your bot on Telegram — it replies with a pairing code
5. Approve yourself:
   ```
   /telegram:access pair <code>
   ```

## Usage

Once paired, just DM the bot on Telegram. Messages are forwarded to Claude and responses are sent back.

### Skills

| Skill | Description |
|---|---|
| `/telegram:configure` | Set up bot token, check status |
| `/telegram:access` | Manage pairings, allowlists, DM/group policy |

### Access Policies

- **pairing** (default) — new users get a code, you approve with `/telegram:access pair <code>`
- **allowlist** — only listed Telegram user IDs can message
- **disabled** — bot ignores all DMs

Set via `/telegram:access policy <mode>`.

### Group Chats

Add the bot to a group, then opt in:
```
/telegram:access group add <chatId>
```
By default the bot only responds when mentioned. Use `--no-mention` to respond to all messages.

## Tools

The MCP server exposes these tools to Claude:

- **reply** — send a message to a Telegram chat
- **react** — add an emoji reaction to a message
- **edit_message** — edit a previously sent message
- **download_attachment** — download files/images from messages
- **fetch_messages** — fetch recent messages from a chat

## File Locations

All state lives in `~/.openclaude/channels/telegram/`:

| File | Purpose |
|---|---|
| `.env` | Bot token (`TELEGRAM_BOT_TOKEN=...`) |
| `access.json` | Access policy, allowlists, pending pairings |
| `approved/` | Per-user approval files (server watches this) |
| `inbox/` | Incoming message queue |

## Requirements

- Python 3.10+
- OpenClaude CLI
