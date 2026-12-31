#!/bin/sh
# GFA Tokenizer: setup for Linux and macOS. "sh setup.sh" for the menu, or name what you want: sh setup.sh app | build | shortcuts
# It prepares what is needed the first time. Tested on Ubuntu; macOS is untested.
cd "$(dirname "$0")" || exit 1

# macOS: install what is missing with Homebrew, as apt does on Ubuntu (not tried on a real Mac)
mac_brew() {
    command -v brew >/dev/null 2>&1 && return 0
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && { eval "$("$b" shellenv)"; return 0; }; done
    printf 'Homebrew installs the missing tools (https://brew.sh). Install it now? [y/N] '
    read -r a; case "$a" in y|Y) ;; *) return 1 ;; esac
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || return 1
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && { eval "$("$b" shellenv)"; return 0; }; done
    return 1
}
if [ "$(uname -s)" = Darwin ]; then
    if ! "${PYTHON:-python3}" -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        if mac_brew && brew install python@3.13 python-tk@3.13; then
            PYTHON="$(brew --prefix)/bin/python3.13"; export PYTHON
        else
            echo "Python 3.11 or newer with tkinter is needed: https://www.python.org/downloads/"
        fi
    fi
fi

build() (
set -e
# missing system packages are installed with apt (Ubuntu, Debian, Mint); sudo asks for your password
if command -v apt-get >/dev/null 2>&1; then
    need=""
    "${PYTHON:-python3}" -c "import ensurepip" 2>/dev/null || need="$need python3-venv"
    "${PYTHON:-python3}" -c "import tkinter" 2>/dev/null || need="$need python3-tk"
    command -v objdump >/dev/null 2>&1 || need="$need binutils"
    if [ -n "$need" ]; then
        echo "Installing:$need"
        sudo apt-get install -y $need || echo "Could not install. Run: sudo apt update && sudo apt install$need"
    fi
fi
PY=.venv-unix/bin/python
# a half-made environment (no pip) is rebuilt
"$PY" -m pip --version >/dev/null 2>&1 || { rm -rf .venv-unix; "${PYTHON:-python3}" -m venv .venv-unix; }
"$PY" -m pip install --quiet --upgrade pip
"$PY" -m pip install --quiet -r requirements.txt pyinstaller
"$PY" -m PyInstaller --noconfirm --clean "GFA Tokenizer.spec"
echo "Built: dist/GFA Tokenizer"
)

# system packages, a Python environment (.venv-unix) and the program's packages
prepare() {
if command -v apt-get >/dev/null 2>&1; then
    need=""
    "${PYTHON:-python3}" -c "import ensurepip" 2>/dev/null || need="$need python3-venv"
    "${PYTHON:-python3}" -c "import tkinter" 2>/dev/null || need="$need python3-tk"
    command -v objdump >/dev/null 2>&1 || need="$need binutils"
    if [ -n "$need" ]; then
        echo "Installing:$need"
        sudo apt-get install -y $need || echo "Could not install. Run: sudo apt update && sudo apt install$need"
    fi
fi
PY=.venv-unix/bin/python
"$PY" -m pip --version >/dev/null 2>&1 || { rm -rf .venv-unix; "${PYTHON:-python3}" -m venv .venv-unix || return 1; }
"$PY" -m pip install --quiet -r requirements.txt || return 1
}

do_app() {
prepare || return 1
"$PY" gfa_tokenizer.py
}

do_shortcuts() {
[ -x "dist/GFA Tokenizer" ] || build || return 1
for dir in "${SETUP_SHORTCUT_DIR:-$HOME/.local/share/applications}" "${SETUP_SHORTCUT_DIR:-$HOME/Desktop}"; do
    mkdir -p "$dir"
    printf '[Desktop Entry]\nType=Application\nName=GFA Tokenizer\nExec="%s"\nPath=%s\nIcon=%s\nTerminal=false\n' \
        "$PWD/dist/GFA Tokenizer" "$PWD" "$PWD/icon.png" > "$dir/GFA Tokenizer.desktop"
    chmod 755 "$dir/GFA Tokenizer.desktop"
done
echo "Shortcuts added."
}

DO="$1"
if [ -z "$DO" ]; then
    printf '\n  GFA Tokenizer\n\n'
    echo '    1. Start app'
    echo '    2. Build the program'
    echo '    3. Add to the applications menu and desktop'
    printf '\n  Pick a number, or Enter to quit: '
    read -r n
    case "$n" in
        1) DO=app ;;
        2) DO=build ;;
        3) DO=shortcuts ;;
        *) exit 0 ;;
    esac
fi
case "$DO" in
    app) do_app ;;
    build) build ;;
    shortcuts) do_shortcuts ;;
    *) echo "Use: sh setup.sh app | build | shortcuts"; exit 2 ;;
esac
