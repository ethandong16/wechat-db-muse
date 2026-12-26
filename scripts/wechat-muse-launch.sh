#!/usr/bin/env bash
# Launch WeChat on a headless Linux box (Muse VM) with Xvfb when no DISPLAY.
# WeChat still runs its normal login flow; scan the QR code from your phone.
#
# Safety for account risk control:
#   - does nothing if WeChat is already running
#   - crash-loop guard: refuses to relaunch more than once per cooldown
#     (default 300s, override with WECHAT_LAUNCH_COOLDOWN=0)
#   - never submits a login or scans a QR code automatically
#
# Usage: wechat-muse-launch.sh
# Then:  wechat-qr.sh /path/to/qr.png   (screenshot to show the QR code)
set -euo pipefail
umask 077

DISP="${WECHAT_DISPLAY:-:99}"
BIN="${WECHAT_BIN:-$(command -v wechat 2>/dev/null || echo /opt/wechat/wechat)}"
STATE_DIR="${WXD_HOME:-$HOME/workspace/wechat-relay}/state"
LAST_LAUNCH_FILE="$STATE_DIR/wechat-last-launch"
COOLDOWN="${WECHAT_LAUNCH_COOLDOWN:-300}"

if [ ! -x "$BIN" ]; then
  echo "WeChat binary not found at $BIN. Install the official Linux WeChat first." >&2
  exit 1
fi

if pgrep -x wechat >/dev/null 2>&1; then
  echo "WeChat is already running (DISPLAY=${DISPLAY:-} )"
  exit 0
fi

mkdir -p "$STATE_DIR" 2>/dev/null || true
chmod 700 "$STATE_DIR" 2>/dev/null || true
now="$(date +%s)"
last="$(cat "$LAST_LAUNCH_FILE" 2>/dev/null || echo 0)"
case "$last" in ''|*[!0-9]*) last=0 ;; esac
if [ "$COOLDOWN" -gt 0 ] && [ "$last" -gt 0 ] && [ $((now - last)) -lt "$COOLDOWN" ]; then
  echo "not launching: previous launch was $((now - last))s ago (cooldown ${COOLDOWN}s)." >&2
  echo "If this is intentional, run with WECHAT_LAUNCH_COOLDOWN=0." >&2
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

printf '%s' "$now" > "$LAST_LAUNCH_FILE"
chmod 600 "$LAST_LAUNCH_FILE" 2>/dev/null || true
setsid dbus-run-session -- "$BIN" >/tmp/wechat-muse.log 2>&1 < /dev/null &
echo "started WeChat on DISPLAY=$DISPLAY (log: /tmp/wechat-muse.log)"
