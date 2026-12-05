#!/usr/bin/env bash
# scholarposter installer
# Usage: ./install.sh [DEST_DIR]   (default: $HOME/scholarposter)
set -Eeuo pipefail  # -E: the ERR trap also fires inside sync_dir

trap 'echo "Installation failed at line $LINENO" >&2' ERR

# ── Resolve paths ─────────────────────────────────────────────────────────────
DEST_DIR="${1:-$HOME/scholarposter}"
DEST_DIR="$(realpath -m "$DEST_DIR")"           # absolute, may not exist yet
SOURCE_DIR="$(cd "$(dirname "$0")" && pwd -P)"  # directory containing this script

# The copy below deletes DEST before it copies: DEST on or around SOURCE would delete the source.
if [[ "$DEST_DIR/" == "$SOURCE_DIR/"* || "$SOURCE_DIR/" == "$DEST_DIR/"* ]]; then
    echo "Error: DEST_DIR ($DEST_DIR) and the source directory ($SOURCE_DIR) must not overlap." >&2
    exit 1
fi

echo "Installing scholarposter to: $DEST_DIR"

# ── Python version check ───────────────────────────────────────────────────────
PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]]; then
    echo "Error: python3 not found. Install Python 3.11 or later." >&2
    exit 1
fi

PY_VER="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
PY_MAJOR="${PY_VER%%.*}"
PY_MINOR="${PY_VER#*.}"

if (( PY_MAJOR < 3 || ( PY_MAJOR == 3 && PY_MINOR < 11 ) )); then
    echo "Error: Python 3.11+ required, found $PY_VER" >&2
    exit 1
fi
echo "  Python $PY_VER — OK"

# ── Create destination directory ───────────────────────────────────────────────
mkdir -p "$DEST_DIR"

# ── Copy source files ──────────────────────────────────────────────────────────
sync_dir() {  # sync_dir SRC DEST: make DEST a copy of SRC
    if command -v rsync &>/dev/null; then
        rsync -a --delete "$1/" "$2/"
    else
        rm -rf "$2"
        cp -r "$1" "$2"
    fi
}

echo "  Copying source files..."
sync_dir "$SOURCE_DIR/scholarposter" "$DEST_DIR/scholarposter"

cp "$SOURCE_DIR/pyproject.toml"      "$DEST_DIR/pyproject.toml"
cp "$SOURCE_DIR/.env.example"        "$DEST_DIR/.env.example"

# Copy docs (the install banner references them)
sync_dir "$SOURCE_DIR/docs" "$DEST_DIR/docs"

# ── Create / reuse virtualenv ──────────────────────────────────────────────────
VENV="$DEST_DIR/.venv"
if [[ ! -d "$VENV" ]]; then
    echo "  Creating virtualenv..."
    "$PYTHON" -m venv --upgrade-deps "$VENV"
else
    echo "  Reusing existing virtualenv..."
fi

# ── Install package ────────────────────────────────────────────────────────────
echo "  Installing dependencies (this may take a minute)..."
"$VENV/bin/pip" install --quiet -e "$DEST_DIR"
# The extractive backend needs the nltk tokenizer data; pip does not install it.
"$VENV/bin/python" -m nltk.downloader -q -d "$VENV/nltk_data" punkt_tab

# ── Make command available on PATH ────────────────────────────────────────────
SYMLINK_DIR="$HOME/.local/bin"
mkdir -p "$SYMLINK_DIR"
ln -sf "$VENV/bin/scholarposter" "$SYMLINK_DIR/scholarposter"
echo "  Symlinked scholarposter → $SYMLINK_DIR/scholarposter"

if [[ ":$PATH:" != *":$SYMLINK_DIR:"* ]]; then
    # The installer never edits a shell rc file: print the line for the user.
    case "$(basename "${SHELL:-bash}")" in
        fish) EXPORT_LINE='set -gx PATH $HOME/.local/bin $PATH' ;;
        *)    EXPORT_LINE='export PATH="$HOME/.local/bin:$PATH"' ;;
    esac
    echo "  ~/.local/bin is not on your PATH. Add this line to your shell rc file:"
    echo "       $EXPORT_LINE"
    export PATH="$SYMLINK_DIR:$PATH"
fi

# ── Scaffold config files (never overwrite) ────────────────────────────────────
if [[ ! -f "$DEST_DIR/config.toml" ]]; then
    (umask 077; cp "$SOURCE_DIR/scholarposter/data/config.example.toml" "$DEST_DIR/config.toml")
    echo "  Created config.toml from example."
else
    echo "  config.toml already exists — not overwritten."
fi

if [[ ! -f "$DEST_DIR/.env" ]]; then
    (umask 077; cp "$DEST_DIR/.env.example" "$DEST_DIR/.env")
    echo "  Created .env from example."
else
    echo "  .env already exists — not overwritten."
fi

# ── Secure permissions ─────────────────────────────────────────────────────────
# config.toml and .env are created 0600 above (umask 077). Secure credential files:
find "$DEST_DIR" -maxdepth 1 -name "*.secret" -exec chmod 600 {} \;

# ── Next-steps banner ──────────────────────────────────────────────────────────
cat <<EOF

✔  Installed to $DEST_DIR
   Command: scholarposter (symlinked to $SYMLINK_DIR/scholarposter)

Next steps:
  1. Set up Mastodon:
       scholarposter auth mastodon --config $DEST_DIR/config.toml

  2. Set up Bluesky (in $DEST_DIR/.env):
       BLUESKY_EMAIL=your@email.com
       BLUESKY_PASSWORD=xxxx-xxxx-xxxx-xxxx
       (Create app password at bsky.app → Settings → App Passwords)

  3. Set up LinkedIn:
       a. Edit $DEST_DIR/.env — fill in LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET
          (see docs/auth-linkedin.md for LinkedIn Developer app setup)
       b. scholarposter auth linkedin --config $DEST_DIR/config.toml

  4. (Optional) Set up summarization — see docs/summarization.md

  5. Test:
       scholarposter run --config $DEST_DIR/config.toml --dry-run

  6. Add to cron (crontab -e):
       */30 * * * * $SYMLINK_DIR/scholarposter run --config $DEST_DIR/config.toml >> $DEST_DIR/scholarposter.cron.log 2>&1

To reinstall after a source update: re-run this script with the same DEST_DIR.
EOF
