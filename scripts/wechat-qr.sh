#!/usr/bin/env bash
# Screenshot the WeChat display (e.g. to show the login QR code).
# Usage: wechat-qr.sh [output.png]
set -euo pipefail
DISP="${DISPLAY:-${WECHAT_DISPLAY:-:99}}"
OUT="${1:-$HOME/workspace/wechat-qr.png}"
mkdir -p "$(dirname "$OUT")"
if command -v import >/dev/null 2>&1; then
  import -display "$DISP" -window root "$OUT"
elif command -v scrot >/dev/null 2>&1; then
  DISPLAY="$DISP" scrot "$OUT"
else
  echo "need ImageMagick (import) or scrot to take screenshots" >&2
  exit 1
fi
echo "$OUT"
