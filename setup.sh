#!/bin/sh
# Setup for Linux and macOS: run "sh setup.sh" for the menu, or give an action: sh setup.sh build
set -e
cd "$(dirname "$0")"
# missing system packages are installed with apt (Ubuntu, Debian, Mint); sudo asks for your password
if command -v apt-get >/dev/null 2>&1; then
    need=""
    command -v python3 >/dev/null || need="$need python3"
    python3 -c "import ensurepip" 2>/dev/null || need="$need python3-venv"
    python3 -c "import tkinter" 2>/dev/null || need="$need python3-tk"
    if [ -n "$need" ]; then
        echo "Installing:$need"
        sudo apt-get install -y $need || echo "Could not install. Run: sudo apt update && sudo apt install$need"
    fi
fi
if ! command -v "${PYTHON:-python3}" >/dev/null 2>&1; then
    echo "Python 3 is needed: https://www.python.org/downloads/"
    exit 1
fi
exec "${PYTHON:-python3}" setup_app.py "$@"
