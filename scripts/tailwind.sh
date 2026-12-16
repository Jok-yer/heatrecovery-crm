#!/usr/bin/env sh
# Download the pinned Tailwind standalone binary (if missing) and build static/css/app.css.
# Usage: scripts/tailwind.sh [--watch]
set -eu

TAILWIND_VERSION="${TAILWIND_VERSION:-v3.4.17}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$ROOT/bin/tailwindcss"

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) ASSET="tailwindcss-linux-x64" ;;
  Linux-aarch64|Linux-arm64) ASSET="tailwindcss-linux-arm64" ;;
  Darwin-arm64) ASSET="tailwindcss-macos-arm64" ;;
  Darwin-x86_64) ASSET="tailwindcss-macos-x64" ;;
  *) echo "Непідтримувана платформа для Tailwind CLI" >&2; exit 1 ;;
esac

if [ ! -x "$BIN" ]; then
  mkdir -p "$ROOT/bin"
  echo "Завантаження Tailwind $TAILWIND_VERSION ($ASSET)..."
  curl -fsSL -o "$BIN" \
    "https://github.com/tailwindlabs/tailwindcss/releases/download/$TAILWIND_VERSION/$ASSET"
  chmod +x "$BIN"
fi

mkdir -p "$ROOT/static/css"
cd "$ROOT"
exec "$BIN" -c tailwind.config.js -i static/src/input.css -o static/css/app.css --minify "$@"
