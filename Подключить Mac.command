#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ "$(/usr/bin/uname -s)" != Darwin ]]; then
  echo "Установщик рассчитан на macOS."
  exit 1
fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if ! command -v brew >/dev/null; then
  echo "Сначала установите Homebrew с https://brew.sh и снова откройте этот файл."
  exit 1
fi
brew install python@3.13 node ffmpeg yt-dlp whisper.cpp tesseract ollama uv
runner="$(brew --prefix python@3.13)/bin/python3.13"
"$runner" auto/setup_media.py
if ! ollama list >/dev/null 2>&1; then
  brew services start ollama
  for attempt in {1..30}; do
    if ollama list >/dev/null 2>&1; then break; fi
    sleep 1
  done
fi
ollama pull qwen3.5:4b
if [[ -s "$HOME/Library/Application Support/StreamCut/worker-key" ]]; then
  "$runner" worker/install.py --enable
else
  read "studio_url?HTTPS-адрес монтажной (Enter для командной): "
  "$runner" worker/pair.py --url "${studio_url:-https://streamcuttt-studio.chulkate.chatgpt.site}"
fi
echo "Монтажная подключена. Этот Mac забирает задания при наличии сети."
