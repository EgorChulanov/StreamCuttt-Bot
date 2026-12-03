"""Process at most one fenced video job per invocation by the user's service manager."""

import argparse
import contextlib
import fcntl
import http.client
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


SUPPORT = (
    Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "StreamCut"
    if sys.platform.startswith("linux")
    else Path.home() / "Library/Application Support/StreamCut"
)
LEASE_GONE = {404, 409, 410}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CloudError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Cloud status {status}")


class Cloud:
    def __init__(self, directory):
        self.key = (directory / "worker-key").read_text().strip()
        self.base = (directory / "cloud-url").read_text().strip().rstrip("/")
        url = urllib.parse.urlsplit(self.base)
        if (
            not self.key
            or not url.hostname
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError("Invalid worker configuration")
        if url.scheme != "https" and not (
            url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost"}
        ):
            raise ValueError("Worker requires HTTPS")
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path, data, *, lease=None):
        headers = {"Authorization": "Bearer " + self.key, "User-Agent": "StreamCut/1.0"}
        if lease is None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(data, ensure_ascii=False).encode()
            req = urllib.request.Request(
                self.base + path, data=payload, headers=headers
            )
        else:
            headers.update(
                {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(os.fstat(data.fileno()).st_size),
                    "X-Streamcut-Lease": lease,
                }
            )
            req = urllib.request.Request(
                self.base + path, data=data, headers=headers, method="PUT"
            )
        try:
            with self.opener.open(req, timeout=100 if lease else 20) as response:
                result = json.loads(response.read(2_000_000))
            if not isinstance(result, dict) or result.get("ok") is False:
                raise CloudError("bad-response")
            return result
        except urllib.error.HTTPError as error:
            error.close()
            raise CloudError(error.code) from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise CloudError("network") from error

    def job(self, action, task, **payload):
        return self.request(
            "/api/worker",
            {"action": action, "id": task["id"], "lease": task["lease"], **payload},
        )


def atomic_json(path, data):
    temp = path.with_suffix(".tmp")
    descriptor = os.open(temp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as writer:
        json.dump(data, writer, ensure_ascii=False)
        writer.flush()
        os.fsync(writer.fileno())
    os.replace(temp, path)
    parent_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)


def claim_job(cloud, attempt_path):
    try:
        request_id = str(uuid.UUID(json.loads(attempt_path.read_text())))
    except FileNotFoundError:
        request_id = str(uuid.uuid4())
        atomic_json(attempt_path, request_id)
    payload = {"action": "claim", "requestId": request_id}
    try:
        reply = cloud.request("/api/worker", payload)
    except CloudError as error:
        if error.status != "network":
            raise
        time.sleep(1)
        reply = cloud.request("/api/worker", payload)
    if "job" not in reply:
        raise CloudError("bad-response")
    return reply["job"]


class Heartbeat:
    def __init__(self, cloud, job):
        self.cloud, self.job = cloud, job
        self.message = "Готовлю монтаж"
        self.lost = False
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def stage(self, message):
        if self.lost:
            raise CloudError(409)
        self.message = str(message)[:180]
        self.changed.set()

    def loop(self):
        while not self.stop.is_set():
            try:
                self.cloud.job("pulse", self.job, message=self.message)
            except CloudError as error:
                if error.status in LEASE_GONE:
                    self.lost = True
                    return
                logging.warning("heartbeat unavailable: %s", error.status)
            self.changed.wait(50)
            self.changed.clear()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.changed.set()
        self.thread.join(22)


@contextlib.contextmanager
def keep_awake():
    binary = shutil.which("caffeinate")
    proc = (
        subprocess.Popen(
            [binary, "-i", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if binary
        else None
    )
    try:
        yield
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def failure_note(exc):
    # Discovery provider diagnostics can contain signed CDN URLs. Only forward local, human-readable messages.
    message = str(exc).splitlines()[0].strip()[:280] if str(exc) else ""
    if (
        message
        and re.match(r"^[А-ЯЁа-яё]", message)
        and not re.search(r"(https?://|[/\\]|[A-Za-z0-9_-]{32,})", message)
    ):
        return message
    if isinstance(exc, subprocess.TimeoutExpired):
        return "Монтаж превысил допустимое время обработки."
    return "Не удалось обработать доступные источники или собрать видео."


def deliver(cloud, job, path, result):
    with path.open("rb") as stream:
        cloud.request(
            "/api/media/" + urllib.parse.quote(str(job["id"]), safe=""),
            stream,
            lease=job["lease"],
        )
    metadata = {
        key: result[key]
        for key in (
            "title",
            "source_url",
            "channel",
            "platform",
            "voice_mode",
            "duration",
        )
    }
    for key in ("source_kind", "avatar_url", "font_style"):
        if key in result:
            metadata[key] = str(result[key])[:800]
    for key in ("scenes", "coverage", "quality"):
        value = result.get(key)
        if value is not None and len(json.dumps(value, ensure_ascii=False).encode()) < 5500:
            metadata[key] = value
    cloud.job("finish", job, **metadata)


def run_once(cloud, work, produce):
    active = work / "active"
    taskfile, resultfile, clip = (
        active / "job.json",
        active / "metadata.json",
        active / "clip.mp4",
    )
    attempt = work / "claim-attempt"
    if taskfile.is_file():
        job = json.loads(taskfile.read_text())
    else:
        job = claim_job(cloud, attempt)
        if job is None:
            attempt.unlink()
            return
        if not isinstance(job, dict) or not job.get("id") or not job.get("lease"):
            raise ValueError("Missing job or lease")
        if active.exists():
            shutil.rmtree(active)
        active.mkdir(mode=0o700)
        atomic_json(taskfile, job)
    # A restart between the two file operations resumes the durable job.
    attempt.unlink(missing_ok=True)
    logging.info(
        "start or resume job %s", re.sub(r"[^0-9a-zA-Z_-]", "", str(job["id"]))[:64]
    )
    try:
        cloud.job("pulse", job, message="Монтажный компьютер проверяет задание")
        with keep_awake(), Heartbeat(cloud, job) as pulse:
            if "failure" in job:
                cloud.job("fail", job, message=job["failure"])
            else:
                if resultfile.is_file() and clip.is_file():
                    result = json.loads(resultfile.read_text())
                else:
                    channels = (
                        job.get("channels", []) if job.get("mode") == "channels" else []
                    )
                    try:
                        if job.get("mode") == "channels" and not channels:
                            raise ValueError("В списке поиска пока нет каналов.")
                        result = produce(
                            channels,
                            active,
                            progress=pulse.stage,
                            exclude_urls=job.get("exclude_urls") or (),
                            exclude_windows=job.get("exclude_windows") or {},
                            voice_mode=job.get("voice_mode") or "dub_male",
                            source_mode=job.get("source_mode") or "archive",
                            game=job.get("game") or "all",
                            font_style=job.get("font_style") or "auto",
                            font_rules=job.get("font_rules") or {},
                            editorial_brief=job.get("editorial_brief") or "",
                            focus=job.get("focus") or "general",
                        )
                        if not clip.is_file() or not clip.stat().st_size:
                            raise ValueError("Монтаж завершился без видеофайла.")
                        for field in (
                            "title",
                            "source_url",
                            "channel",
                            "platform",
                            "voice_mode",
                            "duration",
                        ):
                            if field not in result:
                                raise ValueError("Нет данных о смонтированном видео.")
                        atomic_json(resultfile, result)
                    except CloudError:
                        raise
                    except Exception as error:
                        job["failure"] = failure_note(error)
                        logging.warning("editor failed: %s", type(error).__name__)
                        atomic_json(taskfile, job)
                if "failure" in job:
                    cloud.job("fail", job, message=job["failure"])
                else:
                    pulse.stage("Отправляю готовый ролик")
                    try:
                        deliver(cloud, job, clip, result)
                    except CloudError as error:
                        if error.status not in {400, 413, 415, 422}:
                            raise
                        job["failure"] = (
                            "Облако отклонило формат, размер или данные готового ролика."
                        )
                        atomic_json(taskfile, job)
                        cloud.job("fail", job, message=job["failure"])
        logging.info(
            "cloud acknowledged %s job %s",
            "failed" if "failure" in job else "finished",
            re.sub(r"[^0-9a-zA-Z_-]", "", str(job["id"]))[:64],
        )
        shutil.rmtree(active)
    except CloudError as error:
        if error.status in LEASE_GONE:
            shutil.rmtree(active, ignore_errors=True)
            logging.info("job no longer leased here")
        else:
            raise


def relay_nodul(cloud, directory):
    config = directory / "nodul-hooks.json"
    names = {"job.requested": "NODUL_EDITOR_URL", "clip.ready": "NODUL_REVIEW_URL"}
    try:
        stored = json.loads(config.read_text()) if config.is_file() else {}
    except (OSError, ValueError):
        logging.warning("Настройки пересылки Nodul не читаются")
        return
    targets = {}
    for event, name in names.items():
        url = stored.get(name, "")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname == "webhook.nodul.ru" and not parsed.username and not parsed.password:
            targets[event] = url
    try:
        reply = cloud.request("/api/worker", {"action": "relayNext", "events": list(names)})
        payload = reply.get("event")
        if not payload or payload.get("event") not in names:
            return
        target = reply.get("target") or targets.get(payload["event"])
        parsed = urllib.parse.urlsplit(target or "")
        if parsed.scheme != "https" or parsed.hostname != "webhook.nodul.ru" or parsed.username or parsed.password:
            logging.warning("Сервис вернул неподходящий адрес Nodul")
            return
        request = urllib.request.Request(target,
            headers={"Content-Type": "application/json", "User-Agent": "StreamCut/2.0"},
            data=json.dumps(payload).encode())
        status = 0
        answer = None
        try:
            with cloud.opener.open(request, timeout=110) as result:
                status = result.status
                raw = result.read(16001)
                if len(raw) <= 16000:
                    try:
                        answer = json.loads(raw)
                    except (ValueError, UnicodeError):
                        pass
        except urllib.error.HTTPError as err:
            status = err.code
            err.close()
        except (OSError, http.client.HTTPException):
            pass
        cloud.request("/api/worker", {"action": "relayAck", "event_id": payload["event_id"],
                                      "lease": reply["lease"], "status": status, "result": answer})
        logging.info("Nodul relay %s HTTP %s", payload["event"], status)
    except CloudError as err:
        if err.status != 403:
            logging.warning("Nodul relay unavailable: %s", err.status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=SUPPORT)
    args = parser.parse_args()
    os.umask(0o077)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    directory = args.config.expanduser()
    profile = directory / "branding.json"
    if profile.is_file():
        try:
            brand = json.loads(profile.read_text())
            font_path = Path(brand["file"])
            if (font_path.is_file() and font_path.suffix.lower() in {".ttf", ".otf"}
                    and re.fullmatch(r"[\w .-]{1,50}", brand["family"])):
                os.environ["STREAMCUT_GTA_FONT_PATH"] = str(font_path)
                os.environ["STREAMCUT_GTA_FONT_NAME"] = brand["family"]
        except (OSError, ValueError, KeyError, TypeError):
            logging.warning("Не удалось прочитать настройки гарнитуры")
    work = directory / "jobs"
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (work / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from auto.editor import produce

        try:
            cloud = Cloud(directory)
            relay_nodul(cloud, directory)
            run_once(cloud, work, produce)
            return 0
        except (OSError, ValueError, CloudError, KeyError) as error:
            logging.warning(
                "worker unavailable: %s",
                error if isinstance(error, CloudError) else type(error).__name__,
            )
            return 1


if __name__ == "__main__":
    sys.exit(main())
