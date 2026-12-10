#!/bin/sh
# Run in the foreground; systemd/container supervision is configured separately.
set -eu
bundle_dir=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
: "${GODOT_BIN:?Set GODOT_BIN to the Linux Godot 4.7.2 executable}"
exec "$GODOT_BIN" --headless --audio-driver Dummy --max-fps 60 \
  --path "$bundle_dir" --script res://0-src/server/main.gd \
  -- "${SIGNAL_PORT:-28808}" "${SIGNAL_BIND:-127.0.0.1}"
