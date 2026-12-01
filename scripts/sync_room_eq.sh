#!/bin/sh
# Copy the room tuning page's shared files from a LibreEcho-UI checkout.
# Usage: scripts/sync_room_eq.sh /path/to/LibreEcho-UI
# The analysis (room-eq-dsp.js) and page logic (room-eq.js) are used as they
# are; only the HTML shell and the Home Assistant transport live here.
set -eu
src=${1:?path to a LibreEcho-UI checkout}
dst=$(dirname "$0")/../custom_components/libreecho/frontend
cp "$src/web/js/room-eq-dsp.js" "$src/web/js/room-eq.js" "$dst/"
cp "$src/web/css/room-eq.css" "$src/web/css/auth.css" "$dst/"
cp "$src/web/assets/mark.svg" "$dst/"
commit=$(git -C "$src" rev-parse HEAD)
printf '%s\n' "$commit" >"$dst/LIBREECHO_UI_COMMIT"
echo "Synced from LibreEcho-UI $commit"
