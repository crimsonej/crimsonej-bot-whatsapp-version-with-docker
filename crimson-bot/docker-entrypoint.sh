#!/bin/sh
# Refresh bot code in /data from the image without clobbering runtime state.
# - Code and assets are always overwritten with the image's version.
# - JSON/DB state files are only copied when they don't exist yet.
set -e
SRC=/opt/app
DST=${DATA_DIR:-/data}
mkdir -p "$DST"

cd "$SRC"
# Everything except state files: overwrite.
tar --exclude='*.json' --exclude='*.json.lock' --exclude='*.db' --exclude='*.db-*' \
    --exclude='./vaults' --exclude='./docs' --exclude='./data' --exclude='./trading/cache' \
    -cf - . | tar -xf - -C "$DST"

# State files shipped in the repo (defaults): copy only if missing.
find . \( -name '*.json' \) -not -path './node_modules/*' | while read -r f; do
    if [ ! -e "$DST/$f" ]; then
        mkdir -p "$DST/$(dirname "$f")"
        cp "$f" "$DST/$f"
    fi
done
mkdir -p "$DST/vaults" "$DST/docs" "$DST/data" "$DST/trading/cache/charts"

cd "$DST"
exec "$@"
