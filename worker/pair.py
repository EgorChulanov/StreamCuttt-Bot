"""Pair a renderer with the owner's studio using a ten-minute code."""
import argparse
import getpass
import json
import os
from pathlib import Path
import platform
import sys
import urllib.error
import urllib.parse
import urllib.request

from install import DEST, install, write_atomic

def pair(origin, code, label):
    parsed = urllib.parse.urlsplit(origin.strip().rstrip("/"))
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ValueError("Нужен HTTPS-адрес монтажной без дополнительных параметров.")
    base = parsed.geturl()
    url_file = DEST / "cloud-url"
    if (DEST / "worker-key").exists() or (url_file.is_file() and url_file.read_text().strip() != base):
        raise ValueError("На этом компьютере уже настроена монтажная. Существующее подключение сохранено.")
    data = json.dumps({"code": code, "label": label}).encode()
    req = urllib.request.Request(base + "/api/pair", data=data, headers={"Content-Type": "application/json", "User-Agent": "StreamCut/2.0"})
    class FixedOrigin(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    try:
        with urllib.request.build_opener(FixedOrigin()).open(req, timeout=35) as response:
            key = json.load(response)["workerKey"]
    except urllib.error.HTTPError as err:
        raise ValueError("Подключение отклонено. Проверьте адрес и получите новый код в кабинете.") from err
    DEST.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomic(DEST / "cloud-url", base.encode())
    write_atomic(DEST / "worker-key", key.encode())
    install(True)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://streamcuttt-studio.chulkate.chatgpt.site")
    parser.add_argument("--name", default=platform.node().split(".")[0] or "Mac")
    args = parser.parse_args()
    try:
        pair(args.url, getpass.getpass("Код из раздела «Связь»: "), args.name)
    except (OSError, ValueError) as err:
        sys.exit(str(err))
