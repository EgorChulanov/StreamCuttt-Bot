#!/usr/bin/env bash
set -euo pipefail
if [[ "$(uname -s)" != Linux ]]; then
  echo "Этот установщик предназначен для сервера Linux с systemd." >&2
  exit 1
fi
cd "$(dirname "$0")/.."
export PATH="/home/linuxbrew/.linuxbrew/bin:$HOME/.local/bin:$PATH"
command -v brew >/dev/null || { echo "Нужен Homebrew для Linux: https://docs.brew.sh/Homebrew-on-Linux" >&2; exit 1; }
if ! systemctl --user show-environment >/dev/null; then
  echo "Пользовательская служба systemd недоступна. На Ubuntu или Debian проверьте пакет dbus-user-session и войдите заново." >&2
  exit 1
fi
brew install python@3.13 node ffmpeg yt-dlp whisper.cpp tesseract ollama uv fontconfig
if [[ -z "$(fc-list :lang=ru file)" ]]; then
  font_dir="${XDG_DATA_HOME:-$HOME/.local/share}/fonts/StreamCut"
  mkdir -p "$font_dir"
  install -m 644 auto/assets/NotoSans-Regular.ttf auto/assets/OFL-NotoSans.txt "$font_dir"
  fc-cache "$font_dir"
  if [[ -z "$(fc-list :lang=ru file)" ]]; then
    echo "Система не видит кириллическую гарнитуру. Проверьте fc-list :lang=ru." >&2
    exit 1
  fi
fi
runner="$(brew --prefix python@3.13)/bin/python3.13"
"$runner" auto/setup_media.py
if ! ollama list >/dev/null 2>&1; then
  brew services start ollama
  for attempt in {1..60}; do
    if ollama list >/dev/null 2>&1; then break; fi
    sleep 1
  done
fi
ollama pull qwen3.5:4b
state_dir="${XDG_DATA_HOME:-$HOME/.local/share}/StreamCut"
if [[ -s "$state_dir/worker-key" ]]; then
  "$runner" worker/install.py --enable
else
  read -r -p "Адрес монтажной (Enter для командной): " studio_url
  "$runner" worker/pair.py --url "${studio_url:-https://streamcuttt-studio.chulkate.chatgpt.site}"
fi
echo "Сервер подключён. Для работы после выхода из SSH нужен активный linger пользователя."
