#!/usr/bin/env bash
# Run this on the machine that runs WeChat (ideally a stable home/office
# network, NOT an ephemeral cloud VM). It pushes ONLY the encrypted account
# data to the Muse/processing host, so that host never logs into WeChat.
#
# Prerequisites:
#   - SSH key login to the target host (ssh-copy-id)
#   - the target host has run scripts/install.sh once
#   - copy ~/.config/wechat-db-reader/{passphrase.json,keys.json} to the target
#     host's same directory (scp, mode 600) once after capture-key
#
# Usage:
#   ./push-snapshot.sh user@muse-host
#   ./push-snapshot.sh user@muse-host workspace/wechat-relay/source/xwechat_files
#
# On the target host set in ~/.config/wechat-db-reader/config.env:
#   WECHAT_DATA_ROOT=$HOME/workspace/wechat-relay/source/xwechat_files
set -euo pipefail

TARGET="${1:?usage: $0 user@host [remote-relative-dir]}"
REMOTE_DIR="${2:-workspace/wechat-relay/source/xwechat_files}"
SRC="${WECHAT_DATA_ROOT:-$HOME/Documents/xwechat_files}"

if [ ! -d "$SRC" ]; then
  echo "no WeChat data root at $SRC (set WECHAT_DATA_ROOT)" >&2
  exit 1
fi
command -v rsync >/dev/null 2>&1 || { echo "rsync required" >&2; exit 1; }

rsync -azH --delete \
  --exclude 'cache/' --exclude 'temp/' \
  -e "ssh -o BatchMode=yes" \
  "$SRC/" "$TARGET:$REMOTE_DIR/"

echo "pushed encrypted xwechat_files ($SRC) -> $TARGET:$REMOTE_DIR"
echo "now copy keys once (if not done):"
echo "  scp $HOME/.config/wechat-db-reader/passphrase.json $HOME/.config/wechat-db-reader/keys.json $TARGET:.config/wechat-db-reader/"
