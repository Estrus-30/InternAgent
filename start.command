#!/bin/bash
cd "$(dirname "$0")" || exit 1
export PATH="/Library/Frameworks/Python.framework/Versions/Current/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/.bun/bin:$PATH"
export PYTHONUTF8=1
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python desktop_launcher.py
elif command -v python3 >/dev/null; then
  exec python3 desktop_launcher.py
else
  osascript -e 'display alert "请先从 python.org 安装 Python 3.12，再打开 InternAgent。"'
fi
