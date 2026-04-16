#!/usr/bin/env bash
# One-time setup: install deps and register daily 8 AM cron job
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Installing Python dependencies..."
pip3 install -r "$SCRIPT_DIR/requirements.txt" -q

echo "Creating log directory..."
mkdir -p "$SCRIPT_DIR/logs"

# Add cron job (08:00 daily) if not already present
CRON_CMD="0 8 * * * cd $SCRIPT_DIR && /usr/bin/env python3 $SCRIPT_DIR/daily_ai_news.py >> $SCRIPT_DIR/logs/daily_news.log 2>&1"
( crontab -l 2>/dev/null | grep -qF "daily_ai_news.py" ) && {
  echo "Cron job already registered — skipping."
} || {
  ( crontab -l 2>/dev/null; echo "$CRON_CMD" ) | crontab -
  echo "Cron job registered: runs daily at 08:00"
}

echo ""
echo "Done. Next steps:"
echo "  1. Copy .env.example → .env and fill in your keys"
echo "  2. source .env && python3 daily_ai_news.py   # test run"
echo "  3. The cron job will fire every morning at 08:00"
