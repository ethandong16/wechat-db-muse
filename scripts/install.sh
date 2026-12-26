#!/usr/bin/env bash
# Install wxdump-muse on the Muse VM (or any Linux box) under $HOME.
#
# Layout:
#   ~/workspace/wechat-db/            package + venv + CLI
#   ~/workspace/wechat-relay/         run.sh, wechat-summarize.py, state, snapshots
#   ~/workspace/wechat-inbox/         daily JSONL
#   ~/workspace/daily/                daily markdown digests
#   ~/.config/wechat-db-reader/       config.env (0600), passphrase/keys (0600)
#   ~/hooks/scripts/wechat-db-hook.sh Muse hook probe
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$HOME/workspace/wechat-db"
RELAY="$HOME/workspace/wechat-relay"
CONF_DIR="$HOME/.config/wechat-db-reader"

mkdir -p "$DEST" "$RELAY/state" "$CONF_DIR" \
  "$HOME/workspace/wechat-inbox" "$HOME/workspace/daily" \
  "$HOME/hooks/scripts" "$HOME/hooks/state/wechat-db"
chmod 700 "$CONF_DIR" "$RELAY/state" 2>/dev/null || true

install -m 644 "$SRC/pyproject.toml" "$DEST/"
install -m 644 "$SRC/requirements.txt" "$DEST/"
install -m 644 "$SRC/LICENSE" "$DEST/"
install -m 644 "$SRC/NOTICE.md" "$DEST/"
mkdir -p "$DEST/src"
rm -rf "$DEST/src/wxdump_muse"
cp -a "$SRC/src/wxdump_muse" "$DEST/src/wxdump_muse"

if [ ! -x "$DEST/venv/bin/python" ]; then
  echo "==> creating venv in $DEST/venv"
  python3 -m venv "$DEST/venv"
fi
echo "==> installing dependencies"
"$DEST/venv/bin/python" -m pip install --quiet --upgrade pip
"$DEST/venv/bin/python" -m pip install --quiet -e "$DEST"
"$DEST/venv/bin/wxdump-muse" --help >/dev/null

install -m 755 "$SRC/muse/run.sh" "$RELAY/run.sh"
install -m 644 "$SRC/muse/wechat-summarize.py" "$RELAY/wechat-summarize.py"
install -m 644 "$SRC/muse/cron-prompt.md" "$RELAY/cron-prompt.md"
install -m 644 "$SRC/muse/hook/hook-definition.json" "$RELAY/hook-definition.json"
install -m 755 "$SRC/muse/hook/wechat-db-hook.sh" "$HOME/hooks/scripts/wechat-db-hook.sh"
install -m 755 "$SRC/scripts/wechat-muse-launch.sh" "$DEST/wechat-muse-launch.sh"
install -m 755 "$SRC/scripts/wechat-qr.sh" "$DEST/wechat-qr.sh"
install -m 755 "$SRC/scripts/push-snapshot.sh" "$DEST/push-snapshot.sh"

if [ ! -f "$CONF_DIR/config.env" ]; then
  install -m 600 "$SRC/muse/config.example.env" "$CONF_DIR/config.env"
  echo "created $CONF_DIR/config.env"
else
  chmod 600 "$CONF_DIR/config.env"
  echo "kept existing $CONF_DIR/config.env"
fi

echo
echo "installed:"
echo "  CLI     : $DEST/venv/bin/wxdump-muse"
echo "  run.sh  : $RELAY/run.sh"
echo "  hook    : $HOME/hooks/scripts/wechat-db-hook.sh"
echo
echo "next:"
echo "  1) $DEST/venv/bin/wxdump-muse status"
echo "  2) sudo -E $DEST/venv/bin/wxdump-muse capture-key"
echo "       -> while it waits: log out of WeChat and log back in once"
echo "  3) bash $RELAY/run.sh --force"
