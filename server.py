#!/usr/bin/env python3
"""Локальный кабинет «Контент-завода» и монтаж фрагментов через FFmpeg."""

import argparse
import errno
import json
import math
import mimetypes
import re
import shutil
import subprocess
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import urlopen

from render.render_clip import pick_encoder, render


CABINET = Path(__file__).resolve().parent / "cabinet"
MAX_UPLOAD = 1024 ** 3
MAX_CLIP_SECONDS = 180
CHUNK = 256 * 1024
RENDER_SLOT = threading.Lock()


def copy_bytes(source, target, remaining):
    while remaining:
        data = source.read(min(CHUNK, remaining))
        if not data:
            raise EOFError("Файл получен не целиком.")
        target.write(data)
        remaining -= len(data)


def render_available():
    if not shutil.which("ffprobe"):
        return False
    try:
        pick_encoder(False)
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def clip_bounds(query):
    fields = parse_qs(query, max_num_fields=4)
    try:
        start, end = (float(fields[key][0]) for key in ("start", "end"))
    except (KeyError, ValueError):
        raise ValueError("Укажи начало и конец отрывка в секундах.") from None
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
        raise ValueError("Конец отрывка должен быть позже начала.")
    if end - start > MAX_CLIP_SECONDS:
        raise ValueError("Выбери отрывок длительностью до трёх минут.")
    return start, end


class CabinetHandler(BaseHTTPRequestHandler):
    timeout = 60

    def local_request(self):
        port = self.server.server_port
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if self.headers.get("Host") in hosts and self.headers.get("Origin") in {
            None, *(f"http://{host}" for host in hosts)
        }:
            return True
        self.json_response(403, {"error": "Кабинет доступен только на этом компьютере."})
        return False

    def json_response(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def serve_file(self, path, attachment=False):
        size = path.stat().st_size
        first, last = 0, size - 1
        request_range = None if attachment else self.headers.get("Range")
        if request_range:
            match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", request_range)
            if match and any(match.groups()):
                a, b = match.groups()
                first = int(a) if a else max(0, size - int(b))
                last = min(int(b), size - 1) if a and b else size - 1
            if not match or not any(match.groups()) or first > last:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if request_range else 200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(last - first + 1))
        self.send_header("X-Content-Type-Options", "nosniff")
        if attachment:
            self.send_header("Content-Disposition", 'attachment; filename="clip.mp4"')
            self.send_header("Cache-Control", "no-store")
        else:
            self.send_header("Accept-Ranges", "bytes")
        if request_range:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        if self.command != "HEAD":
            with path.open("rb") as source:
                source.seek(first)
                copy_bytes(source, self.wfile, last - first + 1)

    def do_GET(self):
        if not self.local_request():
            return
        path = unquote(urlsplit(self.path).path)
        if path == "/api/status":
            self.json_response(200, {"application": "content-factory", "renderAvailable": render_available()})
            return
        resource = (CABINET / (path.lstrip("/") or "index.html")).resolve()
        if not resource.is_relative_to(CABINET) or not resource.is_file():
            self.send_error(404)
            return
        self.serve_file(resource)

    do_HEAD = do_GET

    def do_POST(self):
        if not self.local_request():
            return
        request = urlsplit(self.path)
        if request.path != "/api/render":
            self.send_error(404)
            return
        try:
            start, end = clip_bounds(request.query)
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            self.json_response(400, {"error": str(error)})
            return
        if length <= 0 or length > MAX_UPLOAD:
            self.json_response(413, {"error": "Нужен непустой видеофайл размером до 1 ГиБ."})
            return
        if not render_available():
            self.json_response(503, {"error": "На этом компьютере нужны FFmpeg и ffprobe."})
            return
        if not RENDER_SLOT.acquire(blocking=False):
            self.json_response(409, {"error": "Другой ролик монтируется. Повтори после его завершения."})
            return
        try:
            with tempfile.TemporaryDirectory(prefix="content-factory-") as folder:
                source, output = Path(folder) / "video", Path(folder) / "clip.mp4"
                with source.open("wb") as destination:
                    header = self.rfile.read(min(12, length))
                    if header[4:8] not in {b"ftyp", b"moov", b"mdat", b"wide", b"free"} and not header.startswith(b"\x1aE\xdf\xa3"):
                        self.json_response(415, {"error": "Выбери видео в формате MP4, MOV, WebM или MKV."})
                        return
                    destination.write(header)
                    copy_bytes(self.rfile, destination, length - len(header))
                try:
                    render(SimpleNamespace(source=source, output=output, start=start, end=end, srt=None))
                except ValueError as error:
                    self.json_response(422, {"error": str(error)})
                    return
                except subprocess.SubprocessError:
                    self.json_response(422, {"error": "FFmpeg не смог прочитать или смонтировать видео."})
                    return
                self.serve_file(output, attachment=True)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (EOFError, TimeoutError):
            self.json_response(408, {"error": "Загрузка прервалась. Попробуй снова."})
        except OSError:
            self.json_response(500, {"error": "Не удалось сохранить видео на этом компьютере."})
        finally:
            RENDER_SLOT.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--open", action="store_true", help="Открыть кабинет в браузере")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), CabinetHandler)
    except OSError as error:
        if args.open and error.errno == errno.EADDRINUSE:
            address = f"http://127.0.0.1:{args.port}/"
            try:
                with urlopen(address + "api/status", timeout=2) as response:
                    if json.load(response).get("application") == "content-factory":
                        webbrowser.open(address)
                        parser.exit()
            except (OSError, ValueError):
                pass
        parser.exit(1, f"Не удалось открыть кабинет на порту {args.port}. {error}\n")
    with server:
        address = f"http://127.0.0.1:{server.server_port}/"
        print(f"Кабинет открыт на {address}", flush=True)
        if args.open:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
