"""Index a public broadcast before choosing a bounded editing window."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.request

from .discovery import DiscoveryError, _run

CACHE = Path.home() / ".cache/streamcutt/archive-index-v2"
CHUNK = 480
TOPIC = re.compile(
    r"\b(?:easter eggs?|hidden (?:rooms?|entrances?|passages?|locations?|collectibles?)|secret (?:rooms?|doors?|endings?|missions?|entrances?)|secret[s]?\b|collectible[s]?|treasure(?: hunt)?|bunker[s]?|fallout shelter|shipwreck|underwater wreck|ghost ship|ufo|пасхалк\w*|тайник\w*|секрет\w*|скрыт\w+\s+(?:комнат|вход|ход)\w*|бункер\w*|сокровищ\w*|нло)\b",
    re.I,
)
HIDDEN = re.compile(
    r"easter eggs?|secret (?:black |hidden )?(?:rooms?|doors?|endings?|missions?|entrances?|passages?|spots?|bases?|tunnels?|locations?|fighter)|here.s a secret|hidden (?:doors?|rooms?|paths?|tunnels?|entrances?|collectibles?|caves?|bases?|passages?)|пасхалк\w*|тайник\w*|секретн\w* (?:вход|бункер|комнат|ход)\w*|скрыт\w* (?:вход|бункер|комнат|ход)\w*",
    re.I,
)
LOCATION = re.compile(
    r"\b(?:next to|beside|sidewalk|right side|in your car|near|behind|underneath|inside|below|north|south|west|east|across|island|street|gate|entrance|shelter|lighthouse|door|room|map|bridge|tunnel|на карте|за маяком|рядом|север\w*|южн\w*|внутри|вход\w*|двер\w*|под мостом)\b",
    re.I,
)
ACTION = re.compile(
    r"\b(?:hit square|press square|hop in|pull up|turn|enter|follow|walk|go through|go to|jump|slide|climb|reach|press|interact|knock|unlock|head over|take the|use the|ид[тиём]+|зай\w*|найд\w*|откр\w*|спуст\w*|пройти|наж\w*|сверн\w*)\b",
    re.I,
)
RESULT = re.compile(
    r"\b(?:you can (?:hit|see|open)|we (?:found|made it|got in|unlocked)|there it is|here it is|as you can see|leads to|opened|unlocked|we got it|turns out|reveals?|you(?:.ll| will) find|you can find|нашли|наш[её]л|открылась|видно|появи\w*|получили|оказал\w*)\b",
    re.I,
)
PROMO = re.compile(
    r"subscrib|sponsor|promo code|use code|donation|gifted|super chat|shout.?out|thanks? (?:so much )?for|thanks? for watching|check out my|like and subscribe|реклам|подпи[сш]|промокод|донат|спасибо за",
    re.I,
)
UNCERTAIN = re.compile(
    r"i don.t know|i wonder|maybe|perhaps|is there|could be|have to check|might find|going to be primarily|i feel like|i thought|got to be some|want to|suggest the|which .*want|no (?:secret|easter)|наверн|возможно|может быть",
    re.I,
)


def load_catalog():
    return json.loads(Path(__file__).with_name("archive_catalog.json").read_text())


def _request(url, allowed, size, timeout=15):
    """Only request HTTPS assets from the platform's own CDN and validate redirect targets."""

    def validate(value):
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
            or not any(host == h or host.endswith("." + h) for h in allowed)
        ):
            raise ValueError("Платформа вернула неподходящий адрес файла.")

    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            validate(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    validate(url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
        },
    )
    with urllib.request.build_opener(SafeRedirect()).open(
        req, timeout=timeout
    ) as response:
        raw = response.read(size + 1)
    if len(raw) > size:
        raise ValueError("Файл превышает допустимый объём.")
    return raw


def read_cues(body, duration):
    cues = []
    for event in json.loads(body).get("events", []):
        words = " ".join(
            "".join(s.get("utf8", "") for s in event.get("segs", [])).split()
        ).strip()
        if not words or not isinstance(event.get("tStartMs"), (int, float)):
            continue
        start = max(0, event["tStartMs"] / 1000)
        end = min(
            duration, start + max(0.2, float(event.get("dDurationMs") or 1200) / 1000)
        )
        if end > start:
            cues.append({"start": start, "end": end, "text": words})
    cues.sort(key=lambda c: c["start"])
    for first, second in zip(cues, cues[1:]):
        first["end"] = min(first["end"], second["start"])
    return [c for c in cues if c["end"] > c["start"]]


def _caption_index(info):
    duration = float(info["duration"])
    tracks = []
    for key in ("subtitles", "automatic_captions"):
        languages = info.get(key) or {}
        native = [l for l in languages if l.endswith("-orig")]
        for lang in dict.fromkeys(
            [*native, info.get("language") or "en", "en", "ru", *languages]
        ):
            for sub in languages.get(lang, []):
                url = sub.get("url", "")
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                if (
                    sub.get("ext") == "json3"
                    and "tlang" not in query
                    and url not in [t[1] for t in tracks]
                ):
                    tracks.append((lang, url))
    for lang, url in tracks[:3]:
        try:
            cues = read_cues(
                _request(url, ("youtube.com", "googlevideo.com"), 32 * 1024**2),
                duration,
            )
        except (OSError, ValueError, TypeError):
            continue
        if not cues:
            continue
        # Native caption files describe a timeline, including pauses. Track extent and
        # speech coverage are separate numerical measurements in every report.
        extent = cues[-1]["end"] - cues[0]["start"]
        gaps = [b["start"] - a["end"] for a, b in zip(cues, cues[1:])]
        sparse = (
            max(gaps, default=0) > min(300, max(80, 0.02 * duration))
            or sum(c["end"] - c["start"] for c in cues) < 0.18 * duration
        )
        if (
            not sparse
            and extent / duration >= 0.96
            and max(cues[0]["start"], duration - cues[-1]["end"])
            < min(150, 0.03 * duration + 3)
        ):
            return _summary(
                "platform_captions",
                duration,
                cues,
                extent,
                lang.split("-")[0],
                cues[0]["start"],
                cues[-1]["end"],
            )
    return None


def _summary(method, duration, cues, seconds, lang="", first=0, last=None):
    speech_seconds = sum(c["end"] - c["start"] for c in cues)
    return {
        "cues": cues,
        "scan": {
            "method": method,
            "duration": round(duration, 2),
            "scanned_seconds": round(seconds, 2),
            "coverage": round(min(1, seconds / duration), 5),
            "segments": len(cues),
            "complete": True,
            "scope": "complete_native_caption_track"
            if method == "platform_captions"
            else "full_audio_timeline",
            "first_second": round(first, 2),
            "last_second": round(duration if last is None else last, 2),
            "speech_seconds": round(speech_seconds, 2),
            "largest_unvoiced_gap": round(
                max((b["start"] - a["end"] for a, b in zip(cues, cues[1:])), default=0),
                2,
            ),
            "language": lang,
        },
    }


def _atomic(path, value):
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", delete=False, dir=path.parent
    ) as out:
        json.dump(value, out, ensure_ascii=False, separators=(",", ":"))
        p = out.name
    os.replace(p, path)


def _audio_index(info, cache, progress):
    """Fetch one low-bitrate track, verify its full duration, resume ASR by atomic chunks."""
    dur = float(info["duration"])
    formats = [
        f
        for f in info.get("formats", [])
        if f.get("url")
        and f.get("acodec") not in ("none", None)
        and not f.get("has_drm")
    ]
    formats.sort(
        key=lambda f: (
            f.get("vcodec") != "none",
            f.get("abr") or f.get("tbr") or 100000,
        )
    )
    if not formats:
        raise DiscoveryError(
            "У архива нет доступной звуковой дорожки для полного прохода."
        )
    if not shutil.which("whisper-cli"):
        raise DiscoveryError(
            "Для архива без субтитров нужен whisper-cli на компьютере монтажа."
        )
    model = Path(
        os.environ.get(
            "STREAMCUT_ASR_MODEL", Path.home() / ".cache/streamcutt/asr/base.bin"
        )
    )
    if not model.is_file():
        raise DiscoveryError(
            "Для полного распознавания установите локальную модель Whisper."
        )
    audio = cache / "broadcast.ogg"
    parts = cache / "asr"
    parts.mkdir(exist_ok=True)
    if not audio.exists():
        if progress:
            progress("Субтитры недоступны. Загружаю звуковую дорожку всего эфира.")
        part = cache / "broadcast.partial.ogg"
        for fmt in formats[:3]:
            url = fmt["url"]
            headers = {
                **(info.get("http_headers") or {}),
                **(fmt.get("http_headers") or {}),
            }
            args = [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-rw_timeout",
                "20000000",
                "-user_agent",
                headers.get("User-Agent", "Mozilla/5.0"),
            ]
            if headers.get("Referer"):
                args += ["-referer", headers["Referer"]]
            if not url.startswith("https://"):
                continue
            try:
                _run(
                    [
                        *args,
                        "-i",
                        url,
                        "-vn",
                        "-map",
                        "0:a:0",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-c:a",
                        "libopus",
                        "-b:a",
                        "18k",
                        "-y",
                        str(part),
                    ],
                    max(300, dur * 1.2),
                )
                actual = float(
                    _run(
                        [
                            "ffprobe",
                            "-v",
                            "error",
                            "-show_entries",
                            "format=duration",
                            "-of",
                            "default=nw=1:nk=1",
                            str(part),
                        ],
                        15,
                    )
                )
                if abs(actual - dur) > max(5, min(30, 0.005 * dur)):
                    raise DiscoveryError("Платформа вернула только часть аудио.")
                os.replace(part, audio)
                break
            except (DiscoveryError, ValueError):
                part.unlink(missing_ok=True)
        if not audio.is_file():
            raise DiscoveryError("Платформа не отдала полную звуковую дорожку эфира.")
    cues = []
    language = ""
    total = math.ceil(dur / CHUNK)
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        tmp = Path(temp)
        wav = tmp / "chunk.wav"
        prefix = tmp / "asr"
        for n in range(total):
            start = n * CHUNK
            chunk = parts / f"{n:05d}.json"
            if not chunk.exists():
                if progress:
                    progress(f"Распознаю весь архив, часть {n + 1} из {total}.")
                _run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-nostdin",
                        "-ss",
                        str(start),
                        "-i",
                        str(audio),
                        "-t",
                        str(min(CHUNK, dur - start)),
                        "-ar",
                        "16000",
                        "-ac",
                        "1",
                        "-y",
                        str(wav),
                    ],
                    75,
                )
                _run(
                    [
                        "whisper-cli",
                        "-m",
                        str(model),
                        "-l",
                        "auto",
                        "-oj",
                        "-np",
                        "-t",
                        "4",
                        "-of",
                        str(prefix),
                        "-f",
                        str(wav),
                    ],
                    max(360, CHUNK * 2),
                )
                asr = json.loads(prefix.with_suffix(".json").read_text())
                detected = asr.get("result", {}).get("language", "")
                lines = []
                for c in asr.get("transcription", []):
                    a, b = (
                        min(dur, start + c["offsets"][k] / 1000) for k in ("from", "to")
                    )
                    words = " ".join(c.get("text", "").split())
                    if (
                        a < b
                        and words
                        and not re.fullmatch(r"[\[\(][^\]\)]*[\]\)]", words)
                    ):
                        lines.append({"start": a, "end": b, "text": words})
                _atomic(chunk, {"cues": lines, "language": detected})
            saved = json.loads(chunk.read_text())
            cues.extend(saved["cues"])
            language = language or saved["language"]
    return _summary("full_audio_asr", dur, cues, dur, language)


def cached_passage_status(row, focus):
    """Reuse already indexed eligible replays; never add a source outside live discovery."""
    dur = round(row.get("duration") or 0)
    if not dur:
        return 0
    # Playlist cards round duration independently from the watch-page player.
    for delta in (0, -1, 1, -2, 2):
        key = f"{row['source_url']}:{dur + delta}"
        folder = CACHE / hashlib.sha256(key.encode()).hexdigest()[:28]
        index = folder / "index.json"
        if not index.is_file():
            continue
        exclusions = row.get("_exclude_windows") or ()
        signature = (
            hashlib.sha256(
                json.dumps(exclusions, separators=(",", ":")).encode()
            ).hexdigest()[:12]
            if exclusions
            else "all"
        )
        marker = folder / f"passage-v7-{focus}-{signature}.json"
        with contextlib.suppress(ValueError, OSError, KeyError):
            if marker.is_file():
                return int(json.loads(marker.read_text())["eligible"])
            try:
                choose_passage(json.loads(index.read_text()), focus, exclusions)
                status = 1
            except DiscoveryError:
                status = -1
            _atomic(marker, {"eligible": status})
            return status
    return 0


def index_archive(info, progress=None, *, allow_media=True):
    duration = float(info.get("duration") or 0)
    if not 1 <= duration <= 7 * 24 * 3600:
        raise DiscoveryError("Не удалось установить длительность завершённой записи.")
    fingerprint = (
        str(info.get("webpage_url") or info["id"]) + ":" + str(round(duration))
    )
    cache = CACHE / hashlib.sha256(fingerprint.encode()).hexdigest()[:28]
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    dst = cache / "index.json"
    import fcntl

    with (cache / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dst.is_file():
            try:
                cached = json.loads(dst.read_text())
                if (
                    cached["scan"].get("method") != "platform_captions"
                    or "largest_unvoiced_gap" in cached["scan"]
                ):
                    return cached
                q = cached["cues"]
                max_gap = max(
                    (b["start"] - a["end"] for a, b in zip(q, q[1:])), default=0
                )
                if (
                    max_gap <= min(300, max(80, 0.02 * duration))
                    and cached["scan"]["speech_seconds"] >= 0.18 * duration
                ):
                    cached["scan"]["largest_unvoiced_gap"] = round(max_gap, 2)
                    _atomic(dst, cached)
                    return cached
            except (ValueError, OSError, KeyError):
                pass
        if progress:
            progress("Проверяю расшифровку по всей длительности эфира.")
        data = _caption_index(info)
        if data is None:
            if not allow_media:
                return None
            has_audio = any(
                f.get("acodec") not in (None, "none") for f in info.get("formats", [])
            )
            visual_first = not has_audio or bool(
                re.search(
                    r"no commentary|без комментариев", info.get("title", ""), re.I
                )
            )
            data = (
                _screen_index(info, cache, progress)
                if visual_first
                else _audio_index(info, cache, progress)
            )
            if not data["cues"] and not visual_first:
                data = _screen_index(info, cache, progress)
        _atomic(dst, data)
        (cache / "broadcast.ogg").unlink(missing_ok=True)
        return data


def normalize_windows(windows):
    """Merge half-open intervals expressed in absolute original broadcast seconds."""
    valid = []
    for interval in windows or ():
        if not isinstance(interval, (tuple, list)) or len(interval) != 2:
            continue
        a, b = interval
        if any(
            isinstance(x, bool)
            or not isinstance(x, (int, float))
            or not math.isfinite(x)
            for x in (a, b)
        ) or b <= max(0, a):
            continue
        valid.append([max(0, float(a)), float(b)])
    merged = []
    for a, b in sorted(valid):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def overlaps(a, b, intervals):
    return any(a < end and start < b for start, end in intervals)


def choose_passage(index, focus="general", exclude_windows=()):
    blocked = normalize_windows(exclude_windows)
    if not blocked:
        return _choose_one(index, focus)
    duration = index["scan"]["duration"]
    cursor = 0
    plans = []
    for a, b in [*blocked, [duration, duration]]:
        # A small guard absorbs encoder/keyframe rounding, so even two successive
        # renders at adjoining source boundaries cannot repeat a frame.
        end = min(duration, a - 0.5 if a < duration else duration)
        if end - cursor >= 8:
            cues = [
                {**q, "start": q["start"] - cursor, "end": q["end"] - cursor}
                for q in index["cues"]
                if cursor <= q["start"] < q["end"] <= end
            ]
            if cues:
                try:
                    plan = _choose_one(
                        {"cues": cues, "scan": {"duration": end - cursor}}, focus
                    )
                except DiscoveryError:
                    pass
                else:
                    plan["start"] += cursor
                    plan["anchor"]["start"] += cursor
                    for r in plan["ranges"]:
                        r["start"] += cursor
                        r["end"] += cursor
                    plans.append(plan)
        cursor = max(cursor, b + 0.5)
        if cursor >= duration:
            break
    if not plans:
        raise DiscoveryError(
            "В оставшейся части архива нет другого подтверждённого эпизода."
        )
    return max(plans, key=lambda p: p["score"])


# A named cross-game reference is a different editorial story from a tutorial.
# Demand both a named world location and the creator's own explicit comparison.
_REFERENCE = re.compile(
    r"(?:that.s|this is|it.s|there.s|это) (?:an? |the |отсылка )?.{0,60}(?:easter egg|reference to|nod to|пасхалк|отсылк)",
    re.I,
)
_WORK = re.compile(
    r"red dead(?: redemption)?(?: [12]| two)?|vice city|san andreas|gta [345ivx]+|super mario|mario and luigi|silent hill|resident evil|back to the future|breaking bad|twin peaks|red dead redemption|ред дед|вайс сити|сан андреас",
    re.I,
)
_LANDMARK = re.compile(
    r"\b[A-Z][a-z][a-z'’]+(?: [A-Z][a-z'’]+){0,3} (?:Ranch|Street|Bridge|Island|Motel|Hotel|Park|County|Station|Hospital|Mill|Mountain|Beach|Tower)\b"
)


def _named_reference(cues):
    for i, c in enumerate(cues):
        if not re.search(r"easter|reference|nod to|пасхалк|отсыл", c["text"], re.I):
            continue
        near = [
            q for q in cues[max(0, i - 5) : i + 6] if abs(q["start"] - c["start"]) <= 12
        ]
        copy = " ".join(q["text"] for q in near)
        if (
            not _REFERENCE.search(copy)
            or not _WORK.search(copy)
            or PROMO.search(copy)
            or UNCERTAIN.search(copy)
        ):
            continue
        if re.search(
            r"going to be|haven.t found|not found|do you think|not (?:an|a) easter|wonder if|could be|don.t see",
            copy,
            re.I,
        ):
            continue
        named = next((q for q in near if _LANDMARK.search(q["text"])), None)
        work = next((q for q in near if _WORK.search(q["text"])), None)
        if named and work:
            return c, [(named, "location"), (work, "comparison"), (c, "topic")]
    return None


def _shown_object(around, cues):
    # "See these fighter jets?" is a payoff only when the previously identified
    # secret names the same object. An arbitrary "look at you" is not evidence.
    name = re.search(
        r"(?:secret|hidden) (?:black(?:ed.out)? |abandoned |buried )?(fighter jets?|jets?|rooms?|doors?|entrances?|passages?|tunnels?|keys?|bases?|chests?|caves?)\b",
        around,
        re.I,
    )
    if not name:
        return []
    noun = name.group(1).lower().rstrip("s")
    shown = re.compile(
        r"(?:see (?:this|the|these|those)|here(?:.s| is| are)|there(?:.s| is| are)|you can see).{0,45}"
        + re.escape(noun),
        re.I,
    )
    return [q for q in cues if shown.search(q["text"])]


def _choose_one(index, focus):
    cues = index["cues"]
    duration = index["scan"]["duration"]
    stamps = [c["start"] for c in cues]
    if not cues:
        raise DiscoveryError(
            "Полная дорожка проверена. В архиве нет разборчивой речи для связного перевода."
        )
    best = None
    last = -100
    for i, c in enumerate(cues):
        t = c["start"]
        phrase = c["text"]
        the_topic = TOPIC.search(phrase)
        around = " ".join(k["text"] for k in cues[max(0, i - 1) : i + 3])
        if focus == "secrets" and (
            not the_topic
            or not HIDDEN.search(around)
            or UNCERTAIN.search(around)
            or PROMO.search(around)
        ):
            continue
        if t - last < 3 or PROMO.search(phrase) or UNCERTAIN.search(phrase):
            continue
        if focus != "secrets" and not (RESULT.search(phrase) or the_topic):
            continue
        last = t
        a = bisect_left(stamps, t - 48)
        b = bisect_right(stamps, t + 48)
        neighbors = cues[a:b]
        eligible = [
            q
            for q in neighbors
            if not PROMO.search(q["text"]) and not UNCERTAIN.search(q["text"])
        ]

        def matches(regex):
            return [q for q in eligible if regex.search(q["text"])]

        places, actions, results = map(matches, (LOCATION, ACTION, RESULT))
        if focus == "secrets":
            results = [
                *results,
                *[q for q in _shown_object(around, eligible) if q not in results],
            ]
        if not results or not places or (focus == "secrets" and not actions):
            continue
        for result in results:
            route = [q for q in actions if q["start"] <= result["start"] + 3]
            where = [q for q in places if q["start"] <= result["start"] + 6]
            if not where or (focus == "secrets" and not route):
                continue
            place = min(where, key=lambda q: abs(q["start"] - t))
            move = min(route, key=lambda q: abs(q["start"] - t)) if route else place
            timed = [place, move, c, result]
            span = max(q["end"] for q in timed) - min(q["start"] for q in timed)
            if span < 7 or span > 95:
                continue
            root = the_topic.group().lower().rstrip("s") if the_topic else ""
            repeated = sum(root in q["text"].lower() for q in eligible) if root else 0
            promo_count = sum(bool(PROMO.search(q["text"])) for q in neighbors)
            risk_count = sum(bool(UNCERTAIN.search(q["text"])) for q in neighbors)
            specific = 2 if root and root not in ("secret", "easter egg") else 0
            explicit = bool(
                re.search(
                    r"opened|unlocked|we found|we got it|you.ll find|you will find|открылась|нашли|получили",
                    result["text"],
                    re.I,
                )
            )
            score = (
                2.0 * min(5, repeated)
                + specific
                + 3 * explicit
                + min(4, len(where))
                + min(3, len(route))
                + min(3, len(results))
                - 0.5 * promo_count
                - 0.35 * risk_count
                - 0.025 * span
            )
            if best is None or score > best[0]:
                best = (score, c, place, move, result)
    named = _named_reference(cues) if focus == "secrets" and best is None else None
    if named:
        anchor, rows = named
        score = 10.0
        kind = "attributed_reference"
    elif best:
        score, anchor, place, move, result = best
        rows = [
            (place, "location"),
            (move, "action"),
            (anchor, "topic"),
            (result, "result"),
        ]
        kind = "demonstration"
    else:
        raise DiscoveryError(
            "В полном архиве нет подтверждённой сцены с местом, действием и результатом."
        )
    start = max(0, min(c["start"] for c, _ in rows) - 18)
    end = min(duration, max(c["end"] for c, _ in rows) + 18)
    if end - start < 60:
        start = max(0, min(start, duration - 60))
        end = min(duration, max(end, start + 60))
    ranges = [
        {
            "start": round(c["start"], 2),
            "end": round(c["end"], 2),
            "text": c["text"],
            "role": role,
        }
        for c, role in sorted(rows, key=lambda x: x[0]["start"])
    ]
    local = [
        {
            **c,
            "start": round(max(0, c["start"] - start), 3),
            "end": round(min(end, c["end"]) - start, 3),
        }
        for c in cues
        if c["end"] > start and c["start"] < end
    ]
    return {
        "score": score,
        "kind": kind,
        "start": start,
        "length": end - start,
        "ranges": ranges,
        "transcript": local,
        "anchor": {
            "field": "screen_text"
            if anchor.get("kind") == "screen_text"
            else "captions",
            "start": anchor["start"],
            "excerpt": anchor["text"],
        },
    }


def attribution(info, candidate, directory):
    from html.parser import HTMLParser

    class OpenGraph(HTMLParser):
        photo = ""

        def handle_starttag(self, tag, attributes):
            a = dict(attributes)
            if tag == "meta" and a.get("property") == "og:image":
                self.photo = a.get("content", "")

    platform = candidate["platform"]
    name = info.get("channel") or info.get("uploader") or candidate["channel"]
    handle = info.get("uploader_id") if platform == "youtube" else info.get("uploader")
    if not handle or not re.fullmatch(r"@?[\w.\-\u00b7]+", handle):
        handle = candidate["channel"]
    handle = handle.lstrip("@")
    path = ""
    url = ""
    page = info.get("channel_url") if platform == "youtube" else None
    if not page:
        page = (
            f"https://www.youtube.com/@{urllib.parse.quote(handle)}"
            if platform == "youtube"
            else f"https://www.twitch.tv/{urllib.parse.quote(handle)}"
        )
    cache = (
        Path.home()
        / ".cache/streamcutt/channel-images"
        / hashlib.sha256(page.encode()).hexdigest()[:24]
    )
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    local = Path(directory) / "channel-avatar.png"

    def reuse(max_age):
        src = cache / "profile.png"
        receipt = cache / "image.json"
        if (
            src.is_file()
            and receipt.is_file()
            and time.time() - receipt.stat().st_mtime < max_age
        ):
            try:
                entry = json.loads(receipt.read_text())
                shutil.copyfile(src, local)
                return str(local.resolve()), entry["url"]
            except (ValueError, OSError, KeyError):
                pass
        return "", ""

    path, url = reuse(86400)
    if path:
        return {
            "channel_name": name,
            "source_display": name,
            "channel_handle": handle,
            "avatar_path": path,
            "avatar_url": url,
        }
    try:
        data = _request(page, ("youtube.com", "twitch.tv"), 6_000_000)
        tags = OpenGraph()
        tags.feed(data.decode("utf-8", "replace"))
        image = tags.photo
        allowed = (
            ("googleusercontent.com", "ggpht.com", "ytimg.com")
            if platform == "youtube"
            else ("jtvnw.net", "twitchcdn.net")
        )
        if platform == "twitch" and "jtv_user_pictures/" not in image:
            raise ValueError("Нет фото автора.")
        if platform == "youtube" and "ytimg.com/vi/" in image:
            raise ValueError("Изображение серии не является фото автора.")
        content = _request(image, allowed, 4_000_000)
        local = Path(directory) / "channel-avatar.png"
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            raw = Path(tmp) / "image"
            raw.write_bytes(content)
            # Normalise genuine JPEG/WEBP/PNG. The renderer receives only an image.
            _run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-i",
                    str(raw),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=160:160:force_original_aspect_ratio=increase,crop=160:160",
                    "-y",
                    str(local),
                ],
                12,
            )
        path = str(local.resolve())
        url = image
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as staged:
            staged.write(local.read_bytes())
        os.replace(staged.name, cache / "profile.png")
        _atomic(cache / "image.json", {"url": image})
    except (OSError, DiscoveryError, ValueError):
        path, url = reuse(7 * 86400)
    return {
        "channel_name": name,
        "source_display": name,
        "channel_handle": handle,
        "avatar_path": path,
        "avatar_url": url,
    }


def _screen_index(info, cache, progress):
    """Use on-screen text across an entire silent replay, with explicit optical sampling stride."""
    dur = float(info["duration"])
    stride = 10
    engine = shutil.which("tesseract")
    if not engine:
        raise DiscoveryError(
            "Для беззвучной записи нужен Tesseract, чтобы прочитать экранные подсказки."
        )
    formats = [
        f
        for f in info.get("formats", [])
        if isinstance(f.get("height"), (float, int))
        and f["height"] >= 360
        and f.get("vcodec") not in (None, "none")
        and not f.get("has_drm")
        and str(f.get("url", "")).startswith("https://")
    ]
    formats.sort(
        key=lambda f: (
            abs(f["height"] - 480),
            f.get("vcodec", "").startswith("av01"),
            f.get("tbr") or 100000,
        )
    )
    if not formats:
        raise DiscoveryError(
            "Для чтения беззвучного эфира платформа не вернула видеодорожку."
        )
    ocr_dir = (
        Path(os.environ.get("STREAMCUT_MODELS", Path.home() / ".cache/streamcutt"))
        / "ocr"
    )
    lang_args = (
        ["--tessdata-dir", str(ocr_dir), "-l", "eng+rus"]
        if (ocr_dir / "eng.traineddata").is_file()
        and (ocr_dir / "rus.traineddata").is_file()
        else ["-l", "eng"]
    )
    saved = cache / "ocr"
    saved.mkdir(exist_ok=True)
    cues = []
    count = 0
    # One small, disposable storyboard per 4 minutes. Checked chunks survive interruption.
    for n in range(math.ceil(dur / 240)):
        at = n * 240
        length = min(240, dur - at)
        dst = saved / f"{n:05d}.json"
        if not dst.exists():
            if progress:
                progress(
                    f"Читаю экранный текст в беззвучной записи, {round(100 * at / dur)}%."
                )
            with tempfile.TemporaryDirectory(dir=cache) as name:
                temp = Path(name)
                frames = []
                for fmt in formats[:3]:
                    for old in temp.glob("*.jpg"):
                        old.unlink()
                    try:
                        _run(
                            [
                                "ffmpeg",
                                "-nostdin",
                                "-v",
                                "error",
                                "-rw_timeout",
                                "15000000",
                                "-user_agent",
                                (info.get("http_headers") or {}).get(
                                    "User-Agent", "Mozilla/5.0"
                                ),
                                "-ss",
                                str(at),
                                "-i",
                                fmt["url"],
                                "-an",
                                "-t",
                                str(length),
                                "-vf",
                                f"fps=1/{stride}:round=up,scale=768:-2",
                                "-q:v",
                                "4",
                                str(temp / "%05d.jpg"),
                            ],
                            max(90, length * 1.5),
                        )
                        frames = sorted(temp.glob("*.jpg"))
                        if len(frames) >= max(1, math.floor(length / stride)):
                            break
                    except DiscoveryError:
                        pass
                    frames = []
                if not frames:
                    raise DiscoveryError(
                        "Не удалось проверить кадры по всей длине беззвучной записи."
                    )
                lines = []
                for i, image in enumerate(frames):
                    result = _run(
                        [engine, str(image), "stdout", *lang_args, "--psm", "11"], 16
                    ).decode(errors="replace")
                    text = " ".join(
                        line.strip()
                        for line in result.splitlines()
                        if len(line.strip()) >= 4
                        and re.search(r"[a-zа-я]{3}", line, re.I)
                    )[:450]
                    if text and (not lines or lines[-1]["text"] != text):
                        lines.append(
                            {
                                "start": round(at + i * stride, 2),
                                "end": min(dur, at + (i + 1) * stride),
                                "text": text,
                                "kind": "screen_text",
                            }
                        )
                _atomic(dst, {"cues": lines, "frames": len(frames)})
        part = json.loads(dst.read_text())
        cues.extend(part["cues"])
        count += part["frames"]
    ix = _summary("full_video_ocr_samples", dur, cues, dur)
    ix["scan"].update(
        scope="sampled_frames_across_timeline",
        sample_interval_seconds=stride,
        frames=count,
        speech_seconds=0,
    )
    return ix
