#!/usr/bin/env bash
# Muse one-shot: snapshot + decrypt/query WeChat DB -> append inbox JSONL ->
# regenerate daily digest -> print compact summary of the new batch.
#
#   bash ~/workspace/wechat-relay/run.sh
#   bash ~/workspace/wechat-relay/run.sh --force      # summarize whole day even if no new messages
set -uo pipefail
umask 077

export TZ="${WECHAT_TZ:-Asia/Shanghai}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${WXD_CONFIG_FILE:-$HOME/.config/wechat-db-reader/config.env}"
if [ -f "$CONFIG_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$CONFIG_FILE"
  set +a
fi

STATE_DIR="$HOME/workspace/wechat-relay/state"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR" 2>/dev/null || true

CLI="${WXD_CLI:-$HOME/workspace/wechat-db/venv/bin/wxdump-muse}"
if [ ! -x "$CLI" ]; then
  CLI="$(command -v wxdump-muse 2>/dev/null || true)"
fi
if [ -z "$CLI" ]; then
  echo "[wechat-db] wxdump-muse not found; run the install script first" >&2
  exit 2
fi

FORCE=0
if [ "${1:-}" = "--force" ]; then
  FORCE=1
  shift
fi

sync_out="$("$CLI" sync 2>"$STATE_DIR/sync.err")"
sync_rc=$?
if [ "$sync_rc" -ne 0 ]; then
  echo "[wechat-db] sync failed (exit $sync_rc): $(tail -c 300 "$STATE_DIR/sync.err" 2>/dev/null)" >&2
  exit "$sync_rc"
fi
printf '%s' "$sync_out" > "$STATE_DIR/last-sync.json"
batch_count="$(python3 -c 'import json,sys
try: print(int(json.load(open(sys.argv[1])).get("batch_count") or 0))
except Exception: print(0)' "$STATE_DIR/last-sync.json" 2>/dev/null || echo 0)"

if [ "$FORCE" -eq 0 ] && [ "${batch_count:-0}" -le 0 ]; then
  echo "【微信摘要】无新消息。"
  exit 0
fi

if [ "$FORCE" -eq 1 ] || [ ! -f "$STATE_DIR/last-batch.json" ]; then
  python3 "$SCRIPT_DIR/wechat-summarize.py" "$@"
else
  python3 "$SCRIPT_DIR/wechat-summarize.py" --batch "$STATE_DIR/last-batch.json" "$@"
fi
