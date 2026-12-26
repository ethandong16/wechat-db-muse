#!/usr/bin/env bash
# Launch WeChat on a headless Linux box (Muse VM) with Xvfb when no DISPLAY.
# WeChat still runs its normal login flow; scan the QR code from your phone.
#
# Usage: wechat-muse-launch.sh
# Then:  wechat-qr.sh /path/to/qr.png   (screenshot to show the QR code)
set -euo pipefail

DISP="${WECHAT_DISPLAY:-:99}"
BIN="${WECHAT_BIN:-$(command -v wechat 2>/dev/null || echo /opt/wechat/wechat)}"
if [ ! -x "$BIN" ]; then
  echo "WeChat binary not found at $BIN. Install the official Linux WeChat first." >&2
  exit 1
fi

if [ -z "${DISPLAY:-}" ]; then
  export DISPLAY="$DISP"
  if ! xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then
    command -v Xvfb >/dev/null 2>&1 || {
      echo "Xvfb not installed; install it (apt install xvfb) or run Muse with a GUI display." >&2
      exit 1
    }
    nohup Xvfb "$DISPLAY" -screen 0 "${WECHAT_SCREEN:-1280x900x24}" -nolisten tcp >/tmp/xvfb-wechat.log 2>&1 &
    sleep 1
  fi
fi

if pgrep -x wechat >/dev/null 2>&1; then
  echo "WeChat is already running (DISPLAY=${DISPLAY:-} )"
  exit 0
fi

setsid dbus-run-session -- "$BIN" >/tmp/wechat-muse.log 2>&1 < /dev/null &
echo "started WeChat on DISPLAY=$DISPLAY (log: /tmp/wechat-muse.log)"
