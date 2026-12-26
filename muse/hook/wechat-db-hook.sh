#!/usr/bin/env bash
# Muse hook probe for the local WeChat database.
#
# Cheap check only: `wxdump-muse peek` hashes (path,size,mtime) of the message
# DB/WAL files in the live WeChat data dir. No decryption, no keys, no WeChat
# interaction, no network. Silent unless the DB changed since the last sync,
# then wake the agent (with a cooldown so failed syncs don't spam).
set -euo pipefail
umask 077

if [ -z "${HATCH_HOOK_RUNTIME:-}" ] || [ ! -r "${HATCH_HOOK_RUNTIME}" ]; then
  echo "wechat-db: HATCH_HOOK_RUNTIME is missing/unreadable" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$HATCH_HOOK_RUNTIME"

for fn in silent wake; do
  if ! declare -F "$fn" >/dev/null 2>&1; then
    echo "wechat-db: hook runtime did not define $fn()" >&2
    exit 1
  fi
done

hook_log() {
  if declare -F log >/dev/null 2>&1; then
    log "wechat-db" "$1" || true
  else
    echo "[wechat-db] $1" >&2
  fi
}

CONFIG="${WXD_CONFIG_FILE:-$HOME/.config/wechat-db-reader/config.env}"
if [ -f "$CONFIG" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$CONFIG"
  set +a
fi

CLI="${WXD_CLI:-$HOME/workspace/wechat-db/venv/bin/wxdump-muse}"
if [ ! -x "$CLI" ]; then
  CLI="$(command -v wxdump-muse 2>/dev/null || true)"
fi
if [ -z "$CLI" ]; then
  silent "wechat-db: wxdump-muse not installed" '{}'
fi

out="$("$CLI" peek 2>/dev/null)" || {
  hook_log "peek command failed"
  silent "wechat-db: peek failed" '{}'
}

changed="$(printf '%s' "$out" | python3 -c 'import json,sys
try: print("1" if json.load(sys.stdin).get("changed") else "0")
except Exception: print("0")' 2>/dev/null || echo 0)"

if [ "$changed" != "1" ]; then
  silent "wechat-db: no new database changes" '{}'
fi

STATE_DIR="${HATCH_HOOK_STATE_DIR:-$HOME/hooks/state/wechat-db}"
mkdir -p "$STATE_DIR" 2>/dev/null || true
chmod 700 "$STATE_DIR" 2>/dev/null || true
LAST_WAKE_FILE="$STATE_DIR/last_wake"
COOLDOWN="${WECHAT_HOOK_COOLDOWN:-120}"
now="$(date +%s)"
last="$(cat "$LAST_WAKE_FILE" 2>/dev/null || echo 0)"
case "$last" in ''|*[!0-9]*) last=0 ;; esac
if [ "$last" -gt 0 ] && [ $((now - last)) -lt "$COOLDOWN" ]; then
  silent "wechat-db: changed, wake cooldown active" '{}'
fi

if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
  printf '%s' "$now" > "$LAST_WAKE_FILE" 2>/dev/null || true
fi

wake "WeChat database changed since last sync" '{"reason":"wechat-db"}'
