#!/bin/bash
# Install the Telegram adapter plugin for OpenClaude
set -e

PLUGIN_NAME="openclaude-telegram-adapter"
PLUGIN_DIR="$HOME/.openclaude/plugins/$PLUGIN_NAME"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "Installing $PLUGIN_NAME..."

# Copy plugin to OpenClaude plugins directory
mkdir -p "$PLUGIN_DIR"
cp -r "$SCRIPT_DIR"/.claude-plugin "$PLUGIN_DIR/"
cp -r "$SCRIPT_DIR"/skills "$PLUGIN_DIR/"
cp "$SCRIPT_DIR"/server.py "$PLUGIN_DIR/"
cp "$SCRIPT_DIR"/requirements.txt "$PLUGIN_DIR/"
cp "$SCRIPT_DIR"/.mcp.json "$PLUGIN_DIR/"

# Install Python dependencies
cd "$PLUGIN_DIR"
pip3 install -q -r requirements.txt 2>/dev/null || pip install -q -r requirements.txt

echo ""
echo "Installed to $PLUGIN_DIR"
echo ""
echo "Next steps:"
echo "  1. Start OpenClaude (or run /reload-plugins)"
echo "  2. Set your bot token:  /telegram:configure <token>"
echo "  3. DM your bot on Telegram — it replies with a pairing code"
echo "  4. Approve the pairing:  /telegram:access pair <code>"
