#!/bin/bash
# Install dependencies for the Telegram adapter
set -e
cd "$(dirname "$0")"
pip3 install -q -r requirements.txt 2>/dev/null || pip install -q -r requirements.txt
echo "Dependencies installed."
