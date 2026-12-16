#!/bin/bash
echo ""
echo " Starting Badge Generator..."
echo " This window must stay open while you use the app."
echo ""

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# ── Find a suitable Python 3.10+ ─────────────────────────────────────────────
PYTHON=""
for candidate in \
    /usr/local/bin/python3.13 \
    /usr/local/bin/python3.12 \
    /usr/local/bin/python3.11 \
    /usr/local/bin/python3.10 \
    /opt/homebrew/bin/python3 \
    /opt/homebrew/bin/python3.13 \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/bin/python3.11 \
    /opt/homebrew/bin/python3.10 \
    "$HOME/Library/Python/3.13/bin/python3" \
    "$HOME/Library/Python/3.12/bin/python3" \
    "$HOME/Library/Python/3.11/bin/python3" \
    "$HOME/Library/Python/3.10/bin/python3"; do
    if [ -x "$candidate" ]; then
        MINOR=$("$candidate" -c "import sys; print(sys.version_info.minor)" 2>/dev/null)
        if [ "$MINOR" -ge 10 ] 2>/dev/null; then
            PYTHON="$candidate"
            break
        fi
    fi
done

# ── Auto-download Python 3.12 if no suitable version found ───────────────────
if [ -z "$PYTHON" ]; then
    echo " Python 3.10+ not found. Downloading installer (~45 MB)..."
    echo ""
    ARCH=$(uname -m)
    PY_URL="https://www.python.org/ftp/python/3.12.9/python-3.12.9-macos11.pkg"
    PKG_PATH="$SCRIPT_DIR/python-installer.pkg"
    curl -L --progress-bar "$PY_URL" -o "$PKG_PATH"
    if [ $? -ne 0 ]; then
        echo " ERROR: Could not download Python. Check your internet connection."
        read -p " Press Enter to exit..."
        exit 1
    fi
    echo ""
    echo " Installing Python 3.12 (you may be asked for your Mac password)..."
    sudo installer -pkg "$PKG_PATH" -target /
    rm -f "$PKG_PATH"
    PYTHON="/usr/local/bin/python3.12"
    echo " Python 3.12 installed!"
    echo ""
fi

echo " Using: $("$PYTHON" --version 2>&1)"
echo ""

# ── FIX 1: Rebuild venv if it's broken (e.g. app was moved/renamed) ──────────
VENV_DIR="$SCRIPT_DIR/.venv"
if [ -f "$VENV_DIR/bin/python" ]; then
    "$VENV_DIR/bin/python" -c "import sys" 2>/dev/null
    if [ $? -ne 0 ]; then
        echo " App environment is broken (folder may have moved). Rebuilding..."
        rm -rf "$VENV_DIR"
    fi
fi

if [ ! -f "$VENV_DIR/bin/python" ]; then
    echo " Setting up app environment (one-time, takes ~1 minute)..."
    "$PYTHON" -m venv "$VENV_DIR"
    if [ $? -ne 0 ]; then
        echo " ERROR: Could not create virtual environment."
        read -p " Press Enter to exit..."
        exit 1
    fi
fi

VENV_PYTHON="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"

# ── Install / verify packages ─────────────────────────────────────────────────
"$VENV_PYTHON" -c "import flask, fitz, PIL, barcode, numpy" 2>/dev/null
if [ $? -ne 0 ]; then
    echo " Installing required packages (this may take a minute)..."
    "$VENV_PIP" install flask pymupdf pillow python-barcode numpy --progress-bar on
    if [ $? -ne 0 ]; then
        echo " ERROR: Package installation failed. Check your internet connection."
        read -p " Press Enter to exit..."
        exit 1
    fi
    echo " Setup complete!"
    echo ""
fi

# ── FIX 2: Find an available port (default 5050, fallback to others) ─────────
PORT=5050
for try_port in 5050 5051 5052 5053 5054; do
    if ! lsof -i ":$try_port" &>/dev/null 2>&1; then
        PORT=$try_port
        break
    fi
done
export BADGE_PORT=$PORT

# ── FIX 3: Wait for Flask to actually be ready before opening browser ─────────
echo " Starting app on port $PORT..."

# FIX 1: Kill any leftover Flask on our port from a previous session
existing=$(lsof -ti ":$PORT" 2>/dev/null)
if [ -n "$existing" ]; then
    echo " Closing previous instance on port $PORT..."
    kill $existing 2>/dev/null
    sleep 1
fi

# Set up clean shutdown trap BEFORE starting Flask
trap 'echo ""; echo " Shutting down..."; kill $APP_PID 2>/dev/null; exit 0' INT TERM

"$VENV_PYTHON" app.py &
APP_PID=$!

# FIX 3: Poll until Flask responds before opening browser (up to 30 seconds)
for i in $(seq 1 30); do
    sleep 1
    if curl -s "http://127.0.0.1:$PORT" > /dev/null 2>&1; then
        break
    fi
    # Also check Flask didn't crash immediately
    if ! kill -0 $APP_PID 2>/dev/null; then
        echo " ERROR: App failed to start. Check the output above."
        exit 1
    fi
done
open "http://localhost:$PORT"

echo ""
echo " Badge Generator is running at http://localhost:$PORT"
echo " Press Ctrl+C to stop."
wait $APP_PID
