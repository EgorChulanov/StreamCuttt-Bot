"""Find public stream replays or clips and fetch a bounded segment for editing."""

import concurrent.futures
import datetime as dt
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request


DEFAULT_CHANNELS = (
    {"platform": "twitch", "handle": "eslcs"},
    {"platform": "twitch", "handle": "pgl"},
    {"platform": "youtube", "handle": "IGN"},
)
MAX_SOURCE_SECONDS = 100
YOUTUBE_WINDOW_SECONDS = 48
MAX_BYTES = 100 * 1024 * 1024
FORMAT = "b[height<=720][ext=mp4]/b[height<=720]/bv[height<=720]+ba/worst"
TOPIC_WORDS = re.compile(r"пасхал|секрет|сюрприз|тайн|easter egg|secret|surprise|glitch|gta\s*(?:vi|6)", re.I)

SECRET = re.compile(
    r"\b(?:easter[ -]?eggs?|пасхалк\w*|пасхальн\w*\s+яйц\w*|"
    r"секрет(?:ы|а|ов|ом|н\w*)?|secrets?|hidden[ -](?:quest|room|mission|boss|ending|detail|location)s?|"
    r"скрыт\w*\s+(?:комнат|локаци|квест|детал|мисси|концовк|босс)\w*)\b", re.I)
GAME_CONTEXT = re.compile(
    r"\b(?:gta\s*(?:[ivx]+|[0-9]+)?|grand theft auto|гта\s*\d*|gaming|gameplay|games?|"
    r"игр(?:а|ах|е|ы|овой|овые|овое|овых|ового)|геймплей|прохождени\w*|minecraft|fortnite|"
    r"silent hill|resident evil|zelda|baldur.s gate|witcher|skyrim|hollow knight|stalker|"
    r"final fantasy|borderlands|story mission|hidden quest|hidden boss|сюжетн\w* мисси\w*|"
    r"red dead redemption|rdr2|cyberpunk|elden ring|counter.strike|quest|boss fight|final boss)\b", re.I)
NOT_GAME_SECRET = re.compile(
    r"team secret|secretlab|secret lab chair|secret santa|victoria.s secret|"
    r"секретн\w*\s+промокод|secret (?:discount|coupon|promo|recipe)|secret service|"
    r"никаких пасхалок|пасхалок нет|no easter eggs|no secrets|без секретов", re.I)


def secret_evidence(row):
    """A search ranking, streamer name, GTA tag or number of views alone is insufficient."""
    def clean(value):
        return re.sub(r"https?://\S+", "", str(value or ""))
    title = clean(row.get("title"))
    desc = clean(row.get("description"))[:1800]
    context = title + " " + desc + " " + " ".join(row.get("categories") or [])
    if re.search(r"\b(?:casino|казино|slots stream|sex scenes?|porn|порно)\b", title, re.I):
        return None
    if not GAME_CONTEXT.search(context):
        return None
    for field, value in (("title", title), ("description", desc)):
        for excerpt in re.split(r"[\n.!?]+", value):
            if not excerpt.strip() or NOT_GAME_SECRET.search(excerpt):
                continue
            match = SECRET.search(excerpt)
            if not match:
                continue
            if field == "description" and (excerpt.lstrip().startswith("#") or re.search(
                r"for more|check out|subscribe|follow me|more videos|больше роликов|подписывай|"
                r"в других видео|смотрите также|переходи по ссылке", excerpt, re.I)):
                continue
            return {"field":field, "excerpt":excerpt[max(0,match.start()-95):match.end()+105].strip()}
    return None


class DiscoveryError(RuntimeError):
    pass


def _yt_binary():
    path = shutil.which("yt-dlp") or Path.home() / ".local/bin/yt-dlp"
    if not Path(path).is_file():
        raise DiscoveryError("Не найден yt-dlp. Установите его командой uv tool install 'yt-dlp[default]'.")
    return str(path)


def _download_size(folder):
    total = 0
    for path in folder.iterdir():
        try:
            total += path.stat().st_size
        except FileNotFoundError:
            # yt-dlp promotes a completed .part file by renaming it.
            continue
    return total


def _run(args, timeout, folder=None):
    """Bound the process group, including ffmpeg used by yt-dlp for VOD seeking."""
    with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                start_new_session=True)
        end = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                if time.monotonic() >= end:
                    raise DiscoveryError("Платформа не успела ответить.")
                if folder and _download_size(folder) > MAX_BYTES:
                    raise DiscoveryError("Размер фрагмента превысил 100 МиБ.")
                time.sleep(.25)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        if proc.returncode:
            err.seek(0)
            message = err.read(40000).decode(errors="replace")
            errors = [s for s in message.splitlines() if "ERROR:" in s]
            detail = errors[-1] if errors else "Источник не вернул доступное видео."
            if "not a bot" in detail or "Sign in" in detail:
                raise DiscoveryError("Платформа требует входа для этой записи.")
            detail = re.sub(r'https?://\S+', '', detail)
            raise DiscoveryError(detail[:300])
        out.seek(0)
        return out.read()


def _yt(args, timeout=30, folder=None):
    return _run([_yt_binary(), "--ignore-config", "--no-warnings", "--no-progress",
                 "--socket-timeout", "9", "--retries", "1", "--fragment-retries", "1",
                 "--extractor-retries", "0", "--js-runtimes", "node", *args], timeout, folder)


def _public_json(url, *, headers=None, body=None):
    request = urllib.request.Request(url, headers=headers or {}, data=body)
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.loads(response.read(1_000_000))


def _top_twitch_channels():
    """Use Helix's live audience chart when the account has app credentials."""
    client = os.environ.get("TWITCH_CLIENT_ID")
    secret = os.environ.get("TWITCH_CLIENT_SECRET")
    if not client or not secret:
        return []
    body = urllib.parse.urlencode(dict(client_id=client, client_secret=secret,
                                       grant_type="client_credentials")).encode()
    token = _public_json("https://id.twitch.tv/oauth2/token", body=body)["access_token"]
    charts = _public_json("https://api.twitch.tv/helix/streams?first=3&language=ru",
                          headers={"Client-Id": client, "Authorization": "Bearer " + token})
    return [{"platform": "twitch", "handle": row["user_login"]} for row in charts["data"]]


def _top_youtube_channels():
    """Rank completed gaming broadcasts from the past week through the optional Data API."""
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        return []
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
    query = urllib.parse.urlencode({
        "key": key, "part": "snippet", "type": "video", "eventType": "completed",
        "videoCategoryId": "20", "order": "viewCount", "maxResults": "6",
        "publishedAfter": since.isoformat(timespec="seconds"),
    })
    data = _public_json("https://www.googleapis.com/youtube/v3/search?" + query)
    ids = dict.fromkeys(row["snippet"]["channelId"] for row in data["items"])
    return [{"platform":"youtube", "handle": value} for value in list(ids)[:3]]


def _channel(spec):
    platform = str(spec.get("platform", "")).strip().lower()
    raw = str(spec.get("handle") or spec.get("name") or spec.get("url") or "").strip()
    if platform not in ("twitch", "youtube"):
        raise DiscoveryError("Для поиска нужен канал Twitch или YouTube.")
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.")
        if host != {"twitch": "twitch.tv", "youtube": "youtube.com"}[platform]:
            raise DiscoveryError("Ссылка должна вести на канал выбранной платформы.")
        if parsed.scheme not in ("https", "http"):
            raise DiscoveryError("Ссылка должна вести на открытый канал.")
        parts = urllib.parse.unquote(parsed.path).strip("/").split("/")
        if platform == "youtube" and parts[0] == "channel":
            parts = parts[1:]
        if (not parts or not parts[0] or parts[0].lower() in {"watch", "videos", "clip", "live", "shorts", "directory", "embed", "playlist"}
            or len(parts) > 2 or (len(parts) == 2 and parts[1] not in {"streams","videos","clips","featured"})):
            raise DiscoveryError("Нужно имя канала, например pgl или @IGN.")
        raw = parts[0]
    raw = raw.removeprefix("@")
    pattern = r"[A-Za-z0-9_]{1,25}" if platform == "twitch" else r"[\w.\-\u00b7]{1,100}"
    if not re.fullmatch(pattern, raw):
        raise DiscoveryError("Не удалось распознать имя канала.")
    return platform, raw


def _list_page(url, count=5):
    # Feed cards are public. A short-lived snapshot avoids losing an entire
    # channel on a transient catalog timeout; playback is checked separately.
    root = Path.home() / ".cache/streamcutt/broadcast-feeds"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(f"{url}|{count}".encode()).hexdigest()[:28]
    cache = root / (key + ".json")
    previous = []
    age = 1e9
    try:
        previous = json.loads(cache.read_text())
        age = time.time() - cache.stat().st_mtime
    except (OSError, ValueError):
        pass
    refresh_after = 1200 if url.split("?", 1)[0].rstrip("/").endswith(("/streams", "/videos")) else 180
    if previous and 0 <= age < refresh_after:
        return previous
    try:
        output = _yt(
            [
                "--flat-playlist",
                "--playlist-end",
                str(count),
                "--dump-json",
                "--extractor-args",
                "youtubetab:approximate_date",
                url,
            ],
            28,
        )
        rows = [json.loads(line) for line in output.splitlines() if line.strip()]
    except (DiscoveryError, OSError, ValueError):
        if previous and 0 <= age < 6 * 3600:
            return previous
        raise
    from .archive import _atomic

    keys = (
        "id",
        "url",
        "webpage_url",
        "title",
        "live_status",
        "view_count",
        "timestamp",
        "release_timestamp",
        "duration",
        "channel",
        "uploader",
        "description",
        "language",
    )
    result = [{k: r[k] for k in keys if r.get(k) is not None} for r in rows]
    _atomic(cache, result)
    return result


def _score(title, views, age_days, kind):
    type_weight = {"clip": 6.4, "video": -1.75, "replay": 0}[kind]
    return math.log1p(views) - .19 * age_days + type_weight + (1.3 if TOPIC_WORDS.search(title) else 0)


def _get_candidates(spec, focus="general", source_mode="mixed"):
    platform, name = _channel(spec)
    slug = urllib.parse.quote(name)
    if platform == "twitch":
        base = f"https://www.twitch.tv/{slug}"
        pages = [(base + "/clips?filter=clips&range=24hr", "clip"),
                 (base + "/clips?filter=clips&range=7d", "clip"),
                 (base + "/videos?filter=archives&sort=time", "replay")]
    else:
        channel_path = "/channel/" + slug if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", name) else "/@" + slug
        base = "https://www.youtube.com" + channel_path
        pages = [(base + "/streams", "replay"), (base + "/videos", "video")]
        if focus == "secrets":
            pages.append((base + "/search?query=easter+eggs", "video"))
            pages.append((base + "/search?query=" + urllib.parse.quote("пасхалки"), "video"))
    if source_mode == "archive":
        pages = [(page, kind) for page, kind in pages if kind == "replay"]
    elif source_mode == "clips":
        pages = [(page, kind) for page, kind in pages if kind != "replay"]
    items = {}
    issues = []
    for page, kind in pages:
        try:
            entries = _list_page(page, count=12 if focus == "secrets" else (3 if kind == "replay" else 5))
        except DiscoveryError as exc:
            issues.append(str(exc))
            continue
        for idx, row in enumerate(entries):
            url = str(row.get("webpage_url") or row.get("url") or "")
            if row.get("live_status") in {"is_live", "is_upcoming", "post_live"}:
                continue
            if platform == "youtube" and not re.fullmatch(r"https://www\.youtube\.com/watch\?v=[\w-]{11}", url):
                continue
            if platform == "twitch" and not re.fullmatch(r"https://(?:www\.twitch\.tv/(?:[\w]+/clip/[\w-]+|videos/\d+)|clips\.twitch\.tv/[\w-]+)", url):
                continue
            if source_mode == "archive" and platform == "youtube" and row.get("live_status") != "was_live":
                continue
            if source_mode == "archive" and platform == "twitch" and "/videos/" not in url:
                continue
            if source_mode == "clips" and (row.get("live_status") == "was_live" or "/videos/" in url and platform == "twitch"):
                continue
            if url in items:
                continue
            title = str(row.get("title") or "")
            if not title or title in {"[Private video]", "[Deleted video]"}:
                continue
            stamp = row.get("timestamp") or row.get("release_timestamp")
            views = int(row.get("view_count") or 0)
            age = max(0, (time.time() - stamp)/86400) if stamp else idx + 2
            if age > 31:
                continue
            score = _score(title, views, age, kind)
            items[url] = dict(platform=platform, channel=name, title=title,
                              source_url=url, kind=kind, catalog="channel", views=views, published_at=stamp,
                              score=score, duration=row.get("duration"), language=row.get("language"),
                              description=str(row.get("description") or "")[:1800])
    return list(items.values()), issues


def _popular_gaming_videos(search="GTA 6 стрим хайлайты", search_filter="CAMSBAgDEAE="):
    # Public YouTube search UI: videos from this week, ordered by view count.
    query = urllib.parse.urlencode({"search_query": search, "sp": search_filter})
    playlist = _list_page("https://www.youtube.com/results?" + query, count=12)
    items = []
    now = time.time()
    for row in playlist:
        stamp = row.get("timestamp")
        views = int(row.get("view_count") or 0)
        url = row.get("url") or ""
        if not re.fullmatch(r"https://www\.youtube\.com/watch\?v=[\w-]{11}", url):
            continue
        if not stamp or not 0 <= now-stamp <= 8*86400 or not views:
            continue
        if row.get("live_status") in {"is_live", "is_upcoming", "post_live"}:
            continue
        title = str(row.get("title") or "")
        channel = row.get("channel") or row.get("uploader")
        if not title or not channel:
            continue
        kind = "replay" if row.get("live_status") == "was_live" else "video"
        score = _score(title, views, (now-stamp)/86400, kind)
        items.append(dict(platform="youtube", channel=channel, source_url=url, title=title,
                          kind=kind, catalog="search", views=views, published_at=stamp,
                          score=score, duration=row.get("duration"),
                          language=row.get("language"), description=str(row.get("description") or "")[:1800]))
    return items


def discover(channel_specs, exclude_urls=(), *, focus="general", source_mode="archive", game="all"):
    """Rank recent public items across configured channels; empty list uses discovery channels."""
    if focus not in {"general","secrets"}:
        raise DiscoveryError("Неизвестная тема поиска.")
    if source_mode not in {"archive", "mixed", "clips"} or game not in {"gta", "all"}:
        raise DiscoveryError("Неизвестный режим поиска или игра.")
    specs = list(channel_specs or [])
    trending = not specs
    if trending:
        # The GTA archive catalogue has its own stream feeds. Global live charts
        # mostly list unrelated games and can delay a themed archive request.
        if not (game == "gta" and source_mode == "archive"):
            for charts in (_top_twitch_channels, _top_youtube_channels):
                try:
                    specs.extend(charts())
                except (OSError, KeyError, ValueError):
                    continue
        if game == "gta" or focus == "secrets":
            from .archive import load_catalog
            specs.extend(load_catalog())
        else:
            specs += list(DEFAULT_CHANNELS)
    uniq = {}
    for spec in specs:
        key = _channel(spec)
        uniq[key] = {"platform": key[0], "handle": key[1]}
    excluded = set(exclude_urls or ())
    items = {}
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        spotlights = []
        if trending and source_mode != "archive":
            if focus == "secrets":
                for query in ("GTA 6 пасхалки секреты игры","GTA 6 easter egg hidden gaming secrets",
                              "video game easter eggs hidden quest"):
                    spotlights.append(pool.submit(_popular_gaming_videos, query, "CAMSBggDEAEYAQ=="))
            else:
                spotlights.append(pool.submit(_popular_gaming_videos))
        for rows, issues in pool.map(lambda spec: _get_candidates(spec, focus, source_mode), uniq.values()):
            items.update((r["source_url"], r) for r in rows if r["source_url"] not in excluded)
            errors.extend(issues)
        for spotlight in spotlights:
            try:
                for row in spotlight.result():
                    if source_mode == "clips" and row["kind"] == "replay":
                        continue
                    if row["source_url"] not in excluded:
                        items.setdefault(row["source_url"], row)
            except DiscoveryError as exc:
                errors.append(str(exc))
    if game == "gta":
        gta = re.compile(r"\b(?:gta\s*[0-9ivx]*|grand theft auto|гта\s*\d*)\b", re.I)
        from .archive import load_catalog
        verified_urls={r['archiveUrl'] for r in load_catalog() if r.get('game')=='gta'}
        items = {u:r for u,r in items.items() if gta.search(r['title']+' '+str(r.get('description') or '')) or u in verified_urls}
    if focus == "secrets":
        matching = {}
        for url, row in items.items():
            evidence = secret_evidence(row)
            if row['kind'] == 'replay' and source_mode != 'clips':
                # The author need not mention a discovery in the stream title: actual
                # timed in-stream evidence is required later by the full archive index.
                row={**row,'focus':focus,'score':row['score']+(14 if evidence else 0)}
                matching[url]=row
            elif evidence:
                row = {**row, "focus":focus, "topic_evidence":evidence}
                # Short thematic items can be examined in full. A long replay also needs
                # a timed reference (chapter or caption) before its segment is accepted.
                if row.get("duration") and row["duration"] <= 300:
                    row["score"] += 5
                matching[url] = row
        items = matching
        if not items:
            suffix = " Некоторые каталоги не ответили." if errors else ""
            raise DiscoveryError("Среди просмотренных свежих публикаций нет подтверждённой темы игровых секретов или пасхалок." + suffix)
    if not items:
        detail = (" " + errors[0]) if errors else ""
        raise DiscoveryError("Свежих доступных записей или новых клипов за месяц не найдено." + detail)
    return sorted(items.values(), key=lambda row: (-row["score"], row["source_url"]))


def _bounds(info, limit, focus="general"):
    duration = float(info.get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise DiscoveryError("Длительность записи пока недоступна.")
    length = min(limit, duration)
    if length == duration:
        return 0.0, length, "Готовый короткий фрагмент источника."
    if focus == "secrets":
        anchor = info.get("topic_anchor")
        if anchor:
            offset = 3 if anchor["field"] == "captions" else 0
            start = max(0, min(anchor["start"] - offset, duration-length))
            source = "субтитрах" if anchor["field"] == "captions" else "главе"
            return start, length, "Упоминание темы в " + source + ": " + anchor["excerpt"][:120]
        if duration > 300:
            raise DiscoveryError("В длинной записи не найдена привязка секрета к главе или субтитрам.")
    heatmap = [r for r in info.get("heatmap") or [] if isinstance(r.get("value"), (float,int))
               and isinstance(r.get("start_time"), (float,int))]
    chapters = [r for r in info.get("chapters") or []
                if TOPIC_WORDS.search(r.get("title") or "") and isinstance(r.get("start_time"), (float,int))]
    if heatmap:
        t = max(heatmap, key=lambda r: r["value"])["start_time"] - length * .26
        why = "Окно вокруг пика повторных просмотров."
    elif chapters:
        t = chapters[0]["start_time"]
        why = "Глава записи с игровой темой в заголовке."
    else:
        t = duration * .48 - length / 2
        why = "Пробный интервал из середины архива для анализа звука и речи."
    return round(max(0, min(t, duration - length)), 2), length, why


def _caption_evidence(events, title):
    stop = {"easter","eggs","secret","secrets","hidden","grand","theft","auto","from","with",
            "guide","location","game","find","games","gameplay","what","пасхалки","секреты",
            "прохождение","гайд","найти","игре","секрет","пасхалка"}
    title_words = set(re.findall(r"[^\W\d_]{4,}", title.lower())) - stop
    promo = re.compile(r"for more|stay tuned|subscribe|full guide|full walkthrough|check out|"
                      r"wikis?|guides.{0,25}easter eggs|don't forget|подпис|других ролик", re.I)
    for index, event in enumerate(events):
        stamp = event.get("tStartMs")
        if not isinstance(stamp,(int,float)):
            continue
        passage = []
        for other in events[max(0, index - 2) : index + 3]:
            if abs(other.get("tStartMs", stamp) - stamp) <= 6000:
                passage.append(
                    "".join(s.get("utf8", "") for s in other.get("segs") or [])
                )
        excerpt = " ".join(" ".join(passage).split())
        words = set(re.findall(r"[^\W\d_]{4,}", excerpt.lower()))
        if promo.search(excerpt) or not title_words.intersection(words):
            continue
        if secret_evidence({"title": excerpt, "categories": ["Gaming"]}):
            return {
                "field": "captions",
                "start": stamp / 1000,
                "excerpt": excerpt[:240],
            }
    return None


def _topic_anchor(info):
    for chapter in info.get("chapters") or []:
        text = chapter.get("title") or ""
        stamp = chapter.get("start_time")
        if (
            isinstance(stamp, (int, float))
            and 0 <= stamp < info["duration"]
            and secret_evidence(
                {
                    "title": text,
                    "categories": [
                        *(info.get("categories") or []),
                        info.get("title") or "",
                    ],
                }
            )
        ):
            return {"field": "chapter", "start": stamp, "excerpt": text[:160]}
    if not info.get("webpage_url", "").startswith("https://www.youtube.com/"):
        return None
    for tracks in (info.get("subtitles") or {}, info.get("automatic_captions") or {}):
        for lang in ("ru", "en", "ru-orig", "en-orig"):
            track = next(
                (r for r in tracks.get(lang, []) if r.get("ext") == "json3"), None
            )
            if not track:
                continue
            url = track.get("url") or ""
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme != "https" or parsed.hostname not in {
                "www.youtube.com",
                "youtube.com",
            }:
                continue
            try:
                with urllib.request.urlopen(url, timeout=5) as stream:
                    raw = stream.read(3_000_001)
                if len(raw) > 3_000_000:
                    continue
                marker = _caption_evidence(
                    json.loads(raw).get("events", []), info.get("title") or ""
                )
                if marker:
                    return marker
            except (OSError, ValueError):
                continue
    return None


def _resolve(candidate):
    info = json.loads(
        _yt(
            [
                "--no-playlist",
                "--skip-download",
                "--dump-single-json",
                "-f",
                FORMAT,
                candidate["source_url"],
            ],
            55,
        )
    )
    if info.get("live_status") in {"is_live", "is_upcoming", "post_live"}:
        raise DiscoveryError("Трансляция ещё не завершена.")
    stamp = info.get("timestamp") or info.get("release_timestamp")
    if stamp and time.time() - stamp > 31 * 86400:
        raise DiscoveryError("Этой записи больше месяца.")
    return info


def _replay(info):
    if info.get("live_status") != "was_live" and not info.get("was_live"):
        raise DiscoveryError(
            "Платформа не подтвердила, что запись является завершённым эфиром."
        )


def _media_root():
    return Path.home() / ".cache/streamcutt/preview-media"


def _window_cache(url, start, length):
    key = hashlib.sha256(
        f"{url}|{start:.3f}|{length:.3f}|{FORMAT}".encode()
    ).hexdigest()[:32]
    return _media_root() / key


def _manifest_path(url, focus):
    key = hashlib.sha256(f"v1|{url}|{focus}".encode()).hexdigest()[:32]
    return _media_root() / (key + ".json")


def _remember_archive(result, length, focus):
    from .archive import _atomic

    cache = _window_cache(result["source_url"], result["source_start"], length)
    if not (cache / "receipt.json").is_file():
        return
    if result.get("avatar_path"):
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as output:
            output.write(Path(result["avatar_path"]).read_bytes())
        os.replace(output.name, cache / "profile.png")
    metadata = {k: v for k, v in result.items() if k not in {"path", "avatar_path"}}
    _atomic(
        _manifest_path(result["source_url"], focus),
        {"folder": cache.name, "metadata": metadata},
    )


def _reuse_verified(row, workdir, focus):
    """A recent authenticated-by-download private cache entry for a currently listed replay."""
    from .archive import overlaps

    manifest = _manifest_path(row["source_url"], focus)
    try:
        if not 0 <= time.time() - manifest.stat().st_mtime < 86400:
            return None
        record = json.loads(manifest.read_text())
        data = record["metadata"]
        if (
            data.get("source_url") != row["source_url"]
            or data.get("source_kind") != "archive"
            or not re.fullmatch("[a-f0-9]{32}", record["folder"])
        ):
            return None
        start = data["source_start"]
        if overlaps(start, start + data["duration"], row.get("_exclude_windows", ())):
            return None
        folder = _media_root() / record["folder"]
        receipt = json.loads((folder / "receipt.json").read_text())
        name = receipt["name"]
        if not re.fullmatch(r"source-[0-9a-f]{16}\.(mp4|webm|mkv|mov)", name):
            return None
        media = folder / name
        if not 0 < media.stat().st_size == receipt["bytes"] <= MAX_BYTES:
            return None
        out = Path(workdir)
        out.mkdir(parents=True, exist_ok=True)
        target = out / name
        shutil.copyfile(media, target)
        avatar = ""
        if (folder / "profile.png").is_file():
            profile = out / "channel-avatar.png"
            shutil.copyfile(folder / "profile.png", profile)
            avatar = str(profile.resolve())
        return {
            **data,
            "path": str(target.resolve()),
            "avatar_path": avatar,
            "media_from_cache": True,
        }
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _fetch_media(candidate, info, directory, start, length):
    url = candidate["source_url"]
    # Cache only a successfully validated short edit window. Source visibility
    # and timestamps have already been rechecked by _resolve for every archive run.
    root = _media_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cache = _window_cache(url, start, length)
    for old in root.iterdir():
        try:
            if time.time() - old.stat().st_mtime > 86400:
                if old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)
                elif old.suffix == ".json":
                    old.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
    try:
        receipt = json.loads((cache / "receipt.json").read_text())
        old = cache / receipt["name"]
        actual = float(receipt["duration"])
        if (
            old.is_file()
            and 0 < old.stat().st_size == receipt["bytes"]
            and abs(actual - length) < 12
        ):
            destination = directory / old.name
            shutil.copyfile(old, destination)
            return destination, actual, receipt["metadata"]
    except (ValueError, KeyError, OSError):
        pass
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        scratch = Path(tmp)
        args = [
            "--no-playlist",
            "-f",
            FORMAT,
            "--print",
            "after_move:%(.{title,categories,timestamp,language,description,creator})j",
            "--merge-output-format",
            "mp4",
            "--downloader-args",
            "ffmpeg:-nostats -loglevel error",
            "-o",
            str(scratch / "footage.%(ext)s"),
        ]
        is_partial = length < float(info["duration"])
        # Short public uploads can be fetched within the file-size limit and trimmed
        # locally. Some progressive MP4 servers do not support seeking reliably.
        local_trim = (
            is_partial
            and candidate["platform"] == "youtube"
            and float(info["duration"]) <= 300
        )
        if is_partial and not local_trim:
            args += ["--download-sections", f"*{start:.3f}-{start + length:.3f}"]
        else:
            args += ["--max-filesize", str(MAX_BYTES)]
        if not info.get("formats"):
            args.append(url)
        else:
            # Reuse the formats resolved just above; a second metadata request can
            # receive a different transient player response for the same public video.
            info_file = scratch / "resolved.json"
            info_file.write_text(json.dumps(info), encoding="utf-8")
            args += ["--load-info-json", str(info_file)]
        finished = _yt(args, 170, scratch)
        metadata = json.loads(finished.splitlines()[-1]) if finished.strip() else {}
        results = [
            p
            for p in scratch.glob("footage.*")
            if p.suffix in {".mp4", ".webm", ".mkv", ".mov"}
        ]
        if len(results) != 1 or not 0 < results[0].stat().st_size <= MAX_BYTES:
            raise DiscoveryError("Источник не вернул подходящий видеофайл.")
        source = results[0]
        if local_trim:
            trimmed = scratch / "bounded.mp4"
            _run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-ss",
                    str(start),
                    "-i",
                    str(source),
                    "-t",
                    str(length),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0?",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "23",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                    str(trimmed),
                ],
                90,
                scratch,
            )
            source = trimmed
        probe = json.loads(
            _run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type:format=duration",
                    "-of",
                    "json",
                    str(source),
                ],
                10,
            )
        )
        actual = float(probe["format"].get("duration") or 0)
        if (
            not any(r.get("codec_type") == "video" for r in probe["streams"])
            or not max(1, length - 8) < actual <= length + 12
        ):
            raise DiscoveryError(
                f"Источник вернул {actual:.1f} с вместо запрошенных {length:.1f} с."
            )
        outfile = directory / (
            "source-" + hashlib.sha256(url.encode()).hexdigest()[:16] + source.suffix
        )
        os.replace(source, outfile)
    if outfile.stat().st_size < MAX_BYTES:
        from .archive import _atomic

        cache.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as staged:
            with outfile.open("rb") as content:
                shutil.copyfileobj(content, staged)
        os.replace(staged.name, cache / outfile.name)
        _atomic(
            cache / "receipt.json",
            {
                "name": outfile.name,
                "duration": actual,
                "bytes": outfile.stat().st_size,
                "metadata": metadata,
            },
        )
    return outfile, actual, metadata


def fetch(candidate, workdir, *, progress=None, analyze_archive=True, prepared=None):
    url = candidate["source_url"]
    directory = Path(workdir)
    directory.mkdir(parents=True, exist_ok=True)
    archive_mode = analyze_archive and candidate["kind"] == "replay"
    if prepared:
        info, index, passage = prepared
    elif candidate["kind"] == "clip" and candidate.get("duration"):
        info = candidate
    else:
        info = _resolve(candidate)
    window = (
        YOUTUBE_WINDOW_SECONDS
        if candidate["platform"] == "youtube"
        else MAX_SOURCE_SECONDS
    )
    themed = candidate.get("focus") == "secrets"
    coverage = {}
    if not prepared:
        passage = None
    if archive_mode:
        from .archive import index_archive, choose_passage

        _replay(info)
        if not prepared:
            index = index_archive(info, progress)
            passage = choose_passage(
                index,
                candidate.get("focus", "general"),
                candidate.get("_exclude_windows", ()),
            )
        coverage = index["scan"]
        info = {**info, "topic_anchor": passage["anchor"]}
    elif themed and info.get("duration", 0) > window:
        info = {**info, "topic_anchor": _topic_anchor(info)}
    if passage:
        start, length = passage["start"], passage["length"]
        why = (
            "В эфире автор называет место и сам сравнивает его с другой игрой."
            if passage.get("kind") == "attributed_reference"
            else "В полном архиве найдены место, действие и результат."
        )
    else:
        start, length, why = _bounds(info, window, candidate.get("focus", "general"))
    outfile, actual, metadata = _fetch_media(candidate, info, directory, start, length)
    if themed and not archive_mode:
        actual_metadata = {**candidate, **info, **metadata}
        evidence = secret_evidence(actual_metadata)
        if not evidence:
            raise DiscoveryError(
                "Тема секрета не подтвердилась в метаданных полученного видео."
            )
        candidate = {
            **candidate,
            "title": actual_metadata.get("title") or candidate["title"],
            "topic_evidence": evidence,
            "topic_anchor": info.get("topic_anchor"),
        }
    from .archive import attribution

    credits = attribution(info, candidate, directory)
    if passage:
        candidate = {
            **candidate,
            "coverage": coverage,
            "scan": coverage,
            "transcript": passage["transcript"],
            "source_ranges": passage["ranges"],
            "scenes": passage["ranges"],
            "topic_anchor": passage["anchor"],
            "topic_evidence": passage["anchor"],
        }
    else:
        coverage = {
            "scope": "candidate_window",
            "complete": False,
            "method": "short_source",
            "duration": float(info.get("duration") or actual),
            "scanned_seconds": round(actual, 2),
            "coverage": round(
                min(1, actual / float(info.get("duration") or actual)), 5
            ),
        }
        candidate = {**candidate, "coverage": coverage, "scan": coverage}
    result = {
        **candidate,
        **credits,
        "source_kind": "archive" if archive_mode else candidate["kind"],
        "path": str(outfile.resolve()),
        "source_start": start,
        "duration": actual,
        "description": str(
            metadata.get("description") or info.get("description") or ""
        )[:1000],
        "language": metadata.get("language") or candidate.get("language"),
        "published_at": metadata.get("timestamp")
        or info.get("timestamp")
        or candidate.get("published_at"),
        "categories": metadata.get("categories") or info.get("categories") or [],
        "selection_reason": why,
    }
    result.pop("_exclude_windows", None)
    if archive_mode:
        _remember_archive(result, length, candidate.get("focus", "general"))
    return result


def discover_and_fetch(
    channel_specs,
    workdir,
    exclude_urls=(),
    *,
    focus="general",
    source_mode="archive",
    game="all",
    progress=None,
    exclude_windows=None,
):
    if progress:
        progress("Проверяю записи выбранных каналов Twitch и YouTube.")
    ranked = discover(
        channel_specs, exclude_urls, focus=focus, source_mode=source_mode, game=game
    )
    if exclude_windows:
        from .archive import normalize_windows

        ranked = [
            {
                **row,
                "_exclude_windows": normalize_windows(
                    exclude_windows.get(row["source_url"], ())
                ),
            }
            if row["kind"] == "replay"
            else row
            for row in ranked
        ]
    # Keep one inaccessible platform from consuming all retries.
    first = ranked[0]
    choices = [first]
    alternate = next((r for r in ranked if r["platform"] != first["platform"]), None)
    if alternate:
        choices.append(alternate)
    other_kind = next(
        (r for r in ranked if r not in choices and r["kind"] != first["kind"]), None
    )
    if other_kind:
        choices.append(other_kind)
    choices += [r for r in ranked if r not in choices]
    if focus == "secrets" and source_mode != "archive":
        # Blend public cross-channel discovery with the most recent entries on game
        # channels directly. A blocked search result should not starve known feeds.
        direct = [
            r
            for r in ranked
            if r.get("catalog") == "channel" and 0 < (r.get("duration") or 0) <= 300
        ]
        short = [r for r in ranked if 0 < (r.get("duration") or 0) <= 300]
        ordered = []
        for row in [*direct[:2], *short[:2], *direct[2:4], *short[2:], *ranked]:
            if row not in ordered:
                ordered.append(row)
        choices = ordered
    errors = []
    if source_mode in ("archive", "mixed"):
        archives = [r for r in ranked if r["kind"] == "replay"]
        try:
            return _fetch_archive(archives, workdir, focus, progress)
        except DiscoveryError as exc:
            errors.append(str(exc))
        if source_mode == "archive":
            raise DiscoveryError(errors[-1])
        choices = [r for r in choices if r["kind"] != "replay"]
    for candidate in choices[: 8 if focus == "secrets" else 4]:
        try:
            if progress:
                progress(f"Проверяю публикацию канала {candidate['channel']}.")
            return fetch(candidate, workdir, progress=progress)
        except (DiscoveryError, OSError, ValueError) as exc:
            errors.append(f"{candidate['platform']} {candidate['channel']}: {exc}")
    raise DiscoveryError("Не получилось получить видео. " + " / ".join(errors)[:650])


def _fetch_archive(archives, workdir, focus, progress):
    from .archive import cached_passage_status, index_archive, choose_passage

    if not archives:
        raise DiscoveryError(
            "Свежих завершённых стримов в выбранных источниках не найдено."
        )

    def inspect(candidate):
        info = _resolve(candidate)
        _replay(info)
        ix = index_archive(info, allow_media=False)
        if ix is None:
            return None
        return (
            info,
            ix,
            choose_passage(ix, focus, candidate.get("_exclude_windows", ())),
        )

    deferred = []
    errors = []
    position = 0
    youtube = [r for r in archives if r["platform"] == "youtube"]
    twitch = [r for r in archives if r["platform"] == "twitch"]
    # A channel with a large audience must not monopolise the candidate budget.
    channels = {}
    for row in youtube:
        channels.setdefault(row["channel"].casefold(), []).append(row)
    priority = [r for r in youtube if secret_evidence(r)] if focus == "secrets" else []
    ordered = list(priority)
    for level in range(max((len(v) for v in channels.values()), default=0)):
        for items in channels.values():
            if level < len(items) and items[level] not in ordered:
                ordered.append(items[level])
    # Each verdict includes the used scene intervals for this exact broadcast.
    verdicts = {r["source_url"]: cached_passage_status(r, focus) for r in ordered}
    ordered = [r for r in ordered if verdicts[r["source_url"]] >= 0]
    ordered.sort(
        key=lambda r: (-verdicts[r["source_url"]], bool(r.get("_exclude_windows")))
    )
    if ordered and verdicts[ordered[0]["source_url"]] > 0:
        best = ordered[0]
        saved = _reuse_verified(best, workdir, focus)
        if saved:
            if progress:
                progress(
                    f"Нашёл проверенный эпизод в полном архиве {best['channel']}. Открываю сохранённое видео."
                )
            return saved
    known_unavailable = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        while position < min(len(ordered), 36):
            batch = ordered[position : position + 3]
            position += len(batch)
            if progress:
                progress(
                    f"Проверяю полные расшифровки архивов, записи {position - len(batch) + 1}–{position}."
                )
            futures = [pool.submit(inspect, r) for r in batch]
            for row, future in zip(batch, futures):
                try:
                    if row.get("_exclude_windows"):
                        saved = _reuse_verified(row, workdir, focus)
                        if saved:
                            return saved
                    prepared = future.result()
                    if prepared is None:
                        deferred.append(row)
                        continue
                    return fetch(row, workdir, progress=progress, prepared=prepared)
                except (DiscoveryError, OSError, ValueError) as exc:
                    errors.append(str(exc))
                    if verdicts[row["source_url"]] > 0:
                        known_unavailable = True
                        logging.warning(
                            "Temporary error on indexed archive %s (%s): %.220s",
                            row["channel"],
                            type(exc).__name__,
                            str(exc),
                        )
                        if progress:
                            progress(
                                f"Проверенная запись {row['channel']} временно недоступна. Повторяю загрузку."
                            )
                        try:
                            retry = inspect(row)
                            if retry:
                                return fetch(
                                    row, workdir, progress=progress, prepared=retry
                                )
                        except (DiscoveryError, OSError, ValueError) as retry_error:
                            errors.append(str(retry_error))
    # Twitch generally has no captions. Use its genuine full audio rather than
    # applying a local window to a long archive and calling it a full scan.
    if known_unavailable:
        raise DiscoveryError(
            "Подходящий эпизод найден в полном архиве, но платформа временно не отдала его видео. Загрузку можно повторить."
        )
    pending = [*twitch, *deferred]
    if focus == "secrets":
        pending.sort(
            key=lambda r: (not bool(secret_evidence(r)), r.get("duration") or 1e9)
        )
    for row in pending[:4]:
        try:
            if progress:
                progress("Проверяю полный архив канала " + row["channel"] + ".")
            return fetch(row, workdir, progress=progress)
        except (DiscoveryError, OSError, ValueError) as exc:
            errors.append(str(exc))
    raise DiscoveryError(
        "Подходящий момент в проверенных доступных эфирах не найден. "
        + (errors[-1] if errors else "")
    )
