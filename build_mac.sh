#!/bin/sh
# build_mac.sh - builds GFA Tokenizer as a program on macOS: dist/GFA Tokenizer
# Needs Python 3.11+ (brew install python@3.12 python-tk@3.12).
# Not tested: the author has no Mac. The Windows build is build_windows.bat.
# a half-made environment (no pip) is rebuilt
# macOS builds the same way as Linux, so this runs that script: one set of build steps for both.
exec sh "$(dirname "$0")/build_linux.sh"
