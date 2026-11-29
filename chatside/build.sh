#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PIN_FILE="$SCRIPT_DIR/PIN"
PATCHES_DIR="$SCRIPT_DIR/patches"
BUN_WANTED="1.4.4"

usage() {
  echo "usage: chatside/build.sh <target> [--src <folder>] [--out <folder>]" >&2
  echo "  target: linux-x64, darwin-arm64, windows-x64" >&2
  echo "  chatside/build.sh all [--src <folder>] [--out <folder>]" >&2
  echo "  chatside/build.sh --check" >&2
}

check() {
  if [ ! -f "$PIN_FILE" ]; then
    echo "missing PIN file: $PIN_FILE" >&2
    return 1
  fi
  pin="$(tr -d '[:space:]' < "$PIN_FILE")"
  if ! printf '%s' "$pin" | grep -Eq '^[0-9a-fA-F]{40}$'; then
    echo "PIN must hold 40 hex characters" >&2
    return 1
  fi
  if [ ! -d "$PATCHES_DIR" ]; then
    echo "missing patches folder: $PATCHES_DIR" >&2
    return 1
  fi
  for f in "$PATCHES_DIR"/*; do
    [ -e "$f" ] || continue
    base="$(basename "$f")"
    if [ "$base" = "README.md" ]; then
      continue
    fi
    if [ -f "$f" ]; then
      case "$base" in
        *.patch) ;;
        *)
          echo "patch file name must end in .patch: $base" >&2
          return 1
          ;;
      esac
    fi
  done
  return 0
}

if [ "${1:-}" = "--check" ]; then
  if check; then
    exit 0
  else
    exit 1
  fi
fi

if [ $# -lt 1 ]; then
  usage
  exit 1
fi

TARGET="$1"
shift
case "$TARGET" in
  linux-x64|darwin-arm64|windows-x64|all) ;;
  *)
    echo "unknown target: $TARGET (want linux-x64, darwin-arm64, windows-x64 or all)" >&2
    exit 1
    ;;
esac

SRC="${HOME}/v3/opencode-src"
OUT="${HOME}/v3/chat-builds"
while [ $# -gt 0 ]; do
  case "$1" in
    --src)
      [ $# -ge 2 ] || { echo "--src needs a folder" >&2; exit 1; }
      SRC="$2"; shift 2 ;;
    --out)
      [ $# -ge 2 ] || { echo "--out needs a folder" >&2; exit 1; }
      OUT="$2"; shift 2 ;;
    --src=*) SRC="${1#--src=}"; shift ;;
    --out=*) OUT="${1#--out=}"; shift ;;
    *)
      echo "unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

case "$SRC" in "~"/*) SRC="${HOME}/${SRC#~/}" ;; "~") SRC="$HOME" ;; esac
case "$OUT" in "~"/*) OUT="${HOME}/${OUT#~/}" ;; "~") OUT="$HOME" ;; esac

if ! check; then
  exit 1
fi
PIN="$(tr -d '[:space:]' < "$PIN_FILE")"

if ! command -v bun >/dev/null 2>&1; then
  echo "needs Bun $BUN_WANTED: bun not found" >&2
  exit 1
fi
BUN_GOT="$(bun --version 2>/dev/null | tr -d '[:space:]')"
BUN_GOT="${BUN_GOT#v}"
if [ "$BUN_GOT" != "$BUN_WANTED" ]; then
  echo "needs Bun $BUN_WANTED: found ${BUN_GOT:-unknown}" >&2
  exit 1
fi

if [ ! -d "$SRC" ]; then
  git clone https://github.com/anomalyco/opencode.git "$SRC"
fi
git -C "$SRC" fetch origin "$PIN" 2>/dev/null || git -C "$SRC" fetch origin
git -C "$SRC" checkout --detach "$PIN"

if [ -n "$(git -C "$SRC" status --porcelain)" ]; then
  git -C "$SRC" reset --hard
  git -C "$SRC" clean -fd
  if [ -n "$(git -C "$SRC" status --porcelain)" ]; then
    echo "source folder still dirty after reset: $SRC" >&2
    exit 1
  fi
fi

shopt -s nullglob
PATCH_FILES=("$PATCHES_DIR"/*.patch)
shopt -u nullglob
NPATCHES=${#PATCH_FILES[@]}
if [ "$NPATCHES" -gt 0 ]; then
  for p in "${PATCH_FILES[@]}"; do
    git -C "$SRC" apply "$p"
  done
fi

if ! (cd "$SRC" && bun install --frozen-lockfile); then
  echo "install of the opencode packages failed" >&2
  exit 1
fi

if [ "$TARGET" = "all" ]; then
  TARGETS="linux-x64 darwin-arm64 windows-x64"
else
  TARGETS="$TARGET"
fi

mkdir -p "$OUT"
PIN12="${PIN:0:12}"
for TARGET in $TARGETS; do
  BUILD_START="$(date +%s)"
  # Our own channel name: the session database and the user agent
  # carry it (opencode-erpclaw.db, opencode/erpclaw/...). It was "local"
  # before, the same name as an upstream source build.
  unset OPENCODE_MODELS_SNAPSHOT
  # No error reporting: clear every VITE_SENTRY_* variable so the
  # web build bakes no Sentry DSN into the page.
  for v in ${!VITE_SENTRY_*}; do unset "$v"; done
  # No source map upload: packages/app/vite.config.ts uploads the
  # web build's source maps to Sentry when all three of these are set.
  unset SENTRY_AUTH_TOKEN
  unset SENTRY_ORG
  unset SENTRY_PROJECT
  # The web app is built and embedded: no --skip-web-ui, so `serve`
  # answers the page and the API on one port.
  (cd "$SRC" && OPENCODE_CHANNEL="erpclaw" OPENCODE_TARGET="$TARGET" bun run packages/cli/script/build.ts)
  BUILD_END="$(date +%s)"
  BUILD_SECS=$((BUILD_END - BUILD_START))

  if [ "$TARGET" = "windows-x64" ]; then
    SRC_BIN="$SRC/packages/cli/dist/cli-$TARGET/bin/opencode.exe"
  else
    SRC_BIN="$SRC/packages/cli/dist/cli-$TARGET/bin/opencode"
  fi
  if [ ! -f "$SRC_BIN" ]; then
    echo "build did not produce $SRC_BIN" >&2
    exit 1
  fi

  if [ "$TARGET" = "windows-x64" ]; then
    NAME="erpclaw-$TARGET-$PIN12-p$NPATCHES.exe"
  else
    NAME="erpclaw-$TARGET-$PIN12-p$NPATCHES"
  fi
  DEST="$OUT/$NAME"
  cp "$SRC_BIN" "$DEST"
  (cd "$OUT" && sha256sum "$NAME" > "$NAME.sha256")
  python3 "$SCRIPT_DIR/smoke.py" "$DEST" --real-build
  SIZE="$(wc -c < "$DEST" | tr -d '[:space:]')"
  echo "path: $DEST"
  echo "size: $SIZE bytes"
  echo "time: $BUILD_SECS seconds"
done
