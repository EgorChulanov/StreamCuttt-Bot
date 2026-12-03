"""Automatic highlight editing on the worker. No media or captions leave the worker."""

import argparse
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import textwrap
import time
import unicodedata
from pathlib import Path

from .editor_focus import FOCI, NoTopicHere
from .storyboard import select_scenes, statements

CACHE = Path(os.getenv("STREAMCUT_MODELS", Path.home() / ".cache/streamcutt"))
MODEL = CACHE / "asr/base.bin"
ENV_BIN = CACHE / "voice-env/bin"
MEDIA_INPUT = [
    "-protocol_whitelist",
    "file,pipe",
    "-format_whitelist",
    "mov,matroska,webm,avi,mpegts",
]
VOICE_ALIASES = {
    "original": "original",
    "human": "original",
    "auto": "dub_male",
    "narrated": "dub_male",
    "narration": "dub_male",
    "dub_male": "dub_male",
    "dub_female": "dub_female",
    "ru_male": "dub_male",
    "ru_female": "dub_female",
}


def run(args, timeout=90, **kwargs):
    return subprocess.run(
        [str(i) for i in args],
        capture_output=True,
        check=True,
        timeout=timeout,
        **kwargs,
    ).stdout


def probe(path):
    return json.loads(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height,codec_name:format=duration",
                "-of",
                "json",
                path,
            ],
            15,
        )
    )


def ass_encoder():
    supplied = os.getenv("STREAMCUT_FFMPEG")
    if supplied:
        return supplied
    if (ENV_BIN / "python").is_file():
        return (
            run(
                [
                    ENV_BIN / "python",
                    "-c",
                    "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())",
                ],
                10,
            )
            .decode()
            .strip()
        )
    return "ffmpeg"


def clean(text, limit):
    return " ".join(
        str(text or "").replace("\u2014", ", ").replace("\u00b7", " ").split()
    )[:limit].strip()


def normalize_metadata(value):
    if isinstance(value, dict):
        return {k: normalize_metadata(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_metadata(v) for v in value]
    if isinstance(value, str):
        normalized = re.sub(r"\s*\u2014\s*", ", ", value).replace("\u00b7", ", ")
        return re.sub(r",\s*,+", ",", normalized)
    return value


def filter_scene_claims(visual, source_title, segments):
    """Game identity and hidden references need evidence beyond a model's guess."""
    claims = " ".join(str(visual.get(k, "")) for k in ("title", "hook", "basis"))
    evidence = str(source_title) + " " + " ".join(s["text"] for s in segments)
    signals = (
        r"(?:gta|гта|grand theft auto)\s*[-:]?\s*(?:vi\b|6|шест)",
        r"пасхал|easter[ -]?egg",
        r"секрет|secret|тайник|hidden stash",
    )
    for signal in signals:
        if re.search(signal, claims, re.IGNORECASE) and not re.search(
            signal, evidence, re.IGNORECASE
        ):
            return {**visual, "title": source_title, "hook": "", "basis": ""}
    return visual


def spoken_captions(source):
    rows = source.get("transcript") or source.get("transcript_segments") or []
    return [
        row
        for row in rows
        if isinstance(row, dict) and row.get("kind") != "screen_text"
    ]


def transcribe(wav, directory):
    binary = shutil.which("whisper-cli")
    model = Path(os.environ.get("STREAMCUT_ASR_MODEL", MODEL))
    if not binary or not model.is_file():
        raise RuntimeError("Для распознавания речи нужна локальная модель Whisper.")
    prefix = directory / "speech"
    run(
        [
            binary,
            "-m",
            model,
            "-l",
            "auto",
            "-ojf",
            "-np",
            "-sow",
            "-ml",
            "50",
            "-bs",
            "2",
            "-bo",
            "2",
            "-t",
            "4",
            "-of",
            prefix,
            "-f",
            wav,
        ],
        timeout=180,
    )
    data = json.loads(prefix.with_suffix(".json").read_text())
    segments = []
    for entry in data.get("transcription", []):
        text = clean(entry["text"], 180)
        tokens = [
            t["p"]
            for t in entry.get("tokens", [])
            if t.get("text", "").strip() and not t["text"].startswith("[_")
        ]
        confidence = statistics.mean(tokens) if tokens else 0
        begin, end = (entry["offsets"][k] / 1000 for k in ("from", "to"))
        if (
            confidence >= 0.63
            and end > begin
            and text
            and not re.fullmatch(r"[\s\[\]()♪♫.\-]+", text)
        ):
            segments.append({"start": begin, "end": end, "text": text})
    return segments, data.get("result", {}).get("language", "")


def stamp(seconds):
    n = max(0, round(seconds * 100))
    return f"{n // 360000}:{n // 6000 % 60:02}:{n // 100 % 60:02}.{n % 100:02}"


def escaped(text, width, lines):
    text = re.sub(r"[{}\\\x00-\x1f]", " ", text)
    return r"\N".join(
        textwrap.wrap(clean(text, 210), width, max_lines=lines, placeholder="…")
    )


FONT_STYLES = {"auto", "gta", "sport", "neutral"}


# These are editorial styles for rendered titles. No game logo assets are embedded.
AUTO_FONTS = (
    (r"\bminecraft\b|майнкрафт", "minecraft", "Menlo", "&H0094E2AF"),
    (r"\bfortnite\b|фортнайт", "fortnite", "Avenir Next Condensed", "&H00FFCFB8"),
    (r"league of legends|лига легенд", "league", "Georgia", "&H0088D2EF"),
    (r"elden ring|элден ринг", "elden", "Baskerville", "&H0084C4E1"),
)


def normalized_game(value):
    tokens = " ".join(
        re.findall(
            r"[а-яёa-z0-9]+", unicodedata.normalize("NFKC", str(value)).casefold()
        )
    )
    return re.sub(r"\b(?:grand theft auto|гта|gta)(?: ?(?:vi|v|6|5))?\b", "gta", tokens)


def game_override(rules, source, game):
    if not isinstance(rules, dict):
        return None
    text = (
        " "
        + normalized_game(
            " ".join(
                str(source.get(k) or "")
                for k in ("title", "category", "categories", "game")
            )
            + " "
            + str(game)
        )
        + " "
    )
    valid = [
        (normalized_game(k), v)
        for k, v in rules.items()
        if len(str(k)) <= 100 and v in ("gta", "sport", "neutral")
    ]
    return next(
        (
            style
            for name, style in sorted(valid, key=lambda p: -len(p[0]))
            if name and f" {name} " in text
        ),
        None,
    )


def select_font(style, game, source, directory, font_rules=None):
    if style == "auto":
        style = game_override(font_rules, source, game) or style
    if style not in FONT_STYLES:
        raise ValueError("Неизвестная гарнитура титра.")
    if style == "auto":
        source_text = (
            str(source.get("categories") or "") + " " + str(source.get("title") or "")
        )
        if game != "gta":
            for expression, genre, family, accent in AUTO_FONTS:
                if re.search(expression, source_text, re.IGNORECASE):
                    return genre, family, accent
        if game == "gta" or re.search(
            r"\bGTA\b|grand theft auto|\bГТА\b", source.get("title", ""), re.IGNORECASE
        ):
            style = "gta"
        elif re.search(
            r"counter.strike|valorant|dota|esports|киберспорт",
            str(source.get("categories", "")) + " " + source.get("title", ""),
            re.IGNORECASE,
        ):
            style = "sport"
        else:
            style = "neutral"
    if style == "gta":
        # The team can supply its separately licensed display face on this Mac.
        supplied = os.getenv("STREAMCUT_GTA_FONT_PATH")
        family = os.getenv("STREAMCUT_GTA_FONT_NAME")
        if supplied and family and re.fullmatch(r"[\w .-]{1,50}", family):
            font_file = Path(supplied).expanduser().resolve(strict=True)
            if font_file.suffix.lower() not in (".ttf", ".otf"):
                raise ValueError("Для титров нужен файл OTF или TTF.")
        else:
            family = "Russo One"
            font_file = Path(__file__).parent / "assets/RussoOne-Regular.ttf"
        fonts = directory / "fonts"
        fonts.mkdir(exist_ok=True)
        shutil.copyfile(font_file, fonts / ("game" + font_file.suffix))
        return style, family, "&H00DFB2FF"
    return (
        (style, "DIN Condensed", "&H00A6F1BB")
        if style == "sport"
        else (style, "Arial", "&H00DDE3EC")
    )


def caption_chunks(text):
    # Balance pages of subtitles so the last page cannot consist of one trailing word.
    words = text.split()
    if len(text) <= 45 or len(words) < 3:
        return [text]
    count = math.ceil(len(text) / 42)
    groups = []
    while count > 1 and len(words) > 1:
        target = len(" ".join(words)) / count

        def break_cost(n, words=words, target=target):
            phrase = " ".join(words[:n])
            if len(phrase) > 47:
                return 1000 + len(phrase)
            orphan = bool(
                re.search(
                    r"\b(?:и|в|во|во время|на|под|к|с|от|над|по|для|из|у)$",
                    phrase,
                    re.IGNORECASE,
                )
            )
            return abs(len(phrase) - target) + int(orphan) * 20

        split = min(range(1, len(words)), key=break_cost)
        groups.append(" ".join(words[:split]))
        words = words[split:]
        count -= 1
    groups.append(" ".join(words))
    return groups


def subtitles(
    path,
    title,
    title_font,
    color,
    credit,
    platform,
    scene,
    duration,
    spoken,
    has_avatar,
):
    style = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 2
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Title,{title_font},49,&H00FFFFFF,&H00FFFFFF,&H00110F15,&H640A0810,0,0,0,0,100,100,0,0,1,3,1,7,48,40,209,1
Style: Platform,Arial,19,{color},&H00FFFFFF,&H00251725,&H00251725,-1,0,0,0,100,100,1,0,1,0,0,7,{118 if has_avatar else 48},40,107,1
Style: Credit,Arial,29,&H00FFFFFF,&H00FFFFFF,&H00251725,&H00251725,-1,0,0,0,100,100,0,0,1,0,0,7,{118 if has_avatar else 48},40,131,1
Style: Caption,Arial,38,&H00FFFFFF,&H00FFFFFF,&H0015131D,&H6015131D,-1,0,0,0,100,100,0,0,1,3,1,2,46,46,216,1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""

    def event(a, b, kind, val):
        return f"Dialogue: 0,{stamp(a)},{stamp(b)},{kind},,0,0,0,,{val}"

    output = [
        event(0, duration, "Title", escaped(title, 25, 3)),
        event(0, duration, "Platform", escaped(platform.upper(), 22, 1)),
        event(0, duration, "Credit", escaped(credit, 34, 1)),
    ]
    groups = caption_chunks(scene["ru"])
    total = sum(len(v) for v in groups)
    a = 0
    for i, t in enumerate(groups):
        b = a + min(spoken, duration) * len(t) / max(1, total)
        # Split for display without removing any words.
        wrapped = r"\N".join(
            textwrap.wrap(
                re.sub(r"[{}\\\x00-\x1f]", " ", t),
                width=25,
                break_long_words=False,
                break_on_hyphens=False,
            )
        )
        output.append(event(a, min(duration, b), "Caption", wrapped))
        a = b
    path.write_text(style + "\n".join(output) + "\n", encoding="utf-8")


def pronunciation(text):
    text = re.sub(r"\bGTA\s*(?:VI|6)\b", "Джи ти эй шесть", text, flags=re.IGNORECASE)
    text = re.sub(r"\bGTA\b", "Джи ти эй", text, flags=re.IGNORECASE)
    text = re.sub(
        r"кнопк([ауеиой]*)\s*[«„\"]?Квадрат[»“\"]?",
        "кнопк" + r"\1 с изображением квадрата",
        text,
        flags=re.IGNORECASE,
    )
    for original, spoken in (
        ("Lummox", "Ламмокс"),
        ("Lawton Co.", "Лотон"),
        ("Wank", "Уэнк"),
    ):
        text = re.sub(re.escape(original), spoken, text, flags=re.IGNORECASE)
    return text


def voice_for(mode, text, wav):
    if mode == "original":
        return 0
    name = "irina" if mode == "dub_female" else "dmitri"
    model = CACHE / f"voices/ru_RU-{name}-medium.onnx"
    if not model.exists():
        raise RuntimeError(
            f"Не установлен русский голос {name}. Запустите установщик моделей."
        )
    raw = wav.with_suffix(".raw.wav")
    piper = shutil.which("piper") or str(ENV_BIN / "piper")
    run(
        [
            piper,
            "-m",
            model,
            "-f",
            raw,
            "--length-scale",
            "0.99",
            "--sentence-silence",
            "0.14",
        ],
        input=(pronunciation(text) + "\n").encode(),
        timeout=60,
    )
    # Keep natural internal pauses, trim only silence at the edges of this take.
    edge = "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-49dB:start_silence=0.055"
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            raw,
            "-af",
            edge + ",areverse," + edge + ",areverse",
            wav,
        ],
        30,
    )
    return float(probe(wav)["format"]["duration"])


def portrait_scene(
    path,
    scratch,
    idx,
    scene,
    title,
    theme,
    credit,
    platform,
    avatar,
    portrait,
    mode,
    has_audio,
):
    start, length = scene["start"], scene["end"] - scene["start"]
    wav = scratch / f"voice-{idx}.wav"
    speech = voice_for(mode, scene["ru"], wav)
    speed = min(1.15, max(1.0, speech / max(0.5, length - 0.15))) if speech else 1.0
    spoken = speech / speed if speech else length
    desired = spoken + 0.18 if speech else length
    duration = math.ceil(desired * 24) / 24
    ass = scratch / f"captions-{idx}.ass"
    subtitles(
        ass,
        title,
        theme[1],
        theme[2],
        credit,
        platform,
        scene,
        duration,
        spoken,
        bool(avatar),
    )
    encoder = ass_encoder()
    args = [
        encoder,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-ss",
        f"{start:.3f}",
        *MEDIA_INPUT,
        "-i",
        path,
    ]
    if avatar:
        args += ["-loop", "1", "-framerate", "1", "-i", avatar]
    next_index = 2 if avatar else 1
    if speech:
        args += ["-i", wav]
    elif not has_audio:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    if speech and length > 1.30 * duration:
        # Retain both the setup and the actual result when a shorter translation
        # leaves a long silent middle. Keep motion close to the original speed.
        visible = min(length, duration * 1.12)
        head = visible * 0.48
        tail_start = length - (visible - head)
        timeline = (
            f"[0:v]trim=duration={length:.5f},setpts=PTS-STARTPTS,split=2[lead][payoff];"
            f"[lead]trim=duration={head:.5f},setpts=PTS-STARTPTS[first];"
            f"[payoff]trim=start={tail_start:.5f},setpts=PTS-STARTPTS[last];"
            f"[first][last]concat=n=2:v=1:a=0,setpts=PTS*{duration / visible:.8f},fps=24,setsar=1"
        )
        scene["shots"] = [
            [round(start, 3), round(start + head, 3)],
            [round(start + tail_start, 3), round(start + length, 3)],
        ]
    else:
        timeline = f"[0:v]trim=duration={length:.4f},setpts=(PTS-STARTPTS)*{duration / length:.7f},fps=24,setsar=1"
        scene["shots"] = [[round(start, 3), round(start + length, 3)]]
    if portrait:
        vf = (
            timeline
            + ",scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2,drawbox=0:0:720:340:color=black@0.58:t=fill[layout]"
        )
    else:
        vf = (
            timeline
            + ",split=2[bg][fg];[bg]scale=144:256:force_original_aspect_ratio=increase,"
            "crop=144:256,boxblur=14:2,eq=brightness=-0.34:saturation=0.65,scale=720:1280[back];"
            "[fg]scale=720:860:force_original_aspect_ratio=decrease,setsar=1[scene];"
            "[back][scene]overlay=(W-w)/2:(H-h)/2,setsar=1[layout]"
        )
    layer = "layout"
    if avatar:
        vf += (
            ";[1:v]scale=60:60:force_original_aspect_ratio=increase,crop=60:60,format=rgba,"
            "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lte(hypot(X-29.5,Y-29.5),29.5),255,0)'[badge];"
            "[layout][badge]overlay=46:103[credited]"
        )
        layer = "credited"
    fonts = ":fontsdir=fonts" if (scratch / "fonts").is_dir() else ""
    vf += f";[{layer}]ass={ass.name}{fonts},tpad=stop_mode=clone:stop_duration=0.12[v]"
    if speech:
        af = f"[{next_index}:a]aresample=48000,atempo={speed:.5f},aformat=channel_layouts=stereo,highpass=f=65,alimiter=limit=0.9,apad,atrim=duration={duration:.4f}[a]"
    else:
        inp = "0:a:0" if has_audio else f"{next_index}:a"
        af = f"[{inp}]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={duration:.4f},asetpts=PTS-STARTPTS[a]"
    dest = scratch / f"part-{idx}.mp4"
    run(
        [
            *args,
            "-filter_complex_threads",
            "3",
            "-filter_complex",
            vf + ";" + af,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-t",
            f"{duration:.5f}",
            "-c:v",
            "libx264",
            "-threads",
            "3",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-maxrate",
            "2700k",
            "-bufsize",
            "5400k",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            dest,
        ],
        timeout=210,
        cwd=scratch,
    )
    return duration


def safe_avatar(source, scratch):
    raw = source.get("avatar_path")
    if not raw:
        return None
    path = Path(raw)
    if not path.is_file() or path.stat().st_size > 5_000_000:
        return None
    dest = scratch / "avatar.png"
    try:
        run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "png_pipe,jpeg_pipe,webp_pipe,image2",
                "-i",
                path,
                "-vf",
                "scale=96:96:force_original_aspect_ratio=increase,crop=96:96",
                "-frames:v",
                "1",
                dest,
            ],
            15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return dest if dest.exists() else None


def edit_source(
    source,
    workdir,
    *,
    progress=None,
    voice_mode="dub_male",
    focus="general",
    font_style="auto",
    game="all",
    editorial_brief="",
    font_rules=None,
):
    if focus not in FOCI or voice_mode not in VOICE_ALIASES:
        raise ValueError("Неизвестная тема или режим звука.")
    directory = Path(workdir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = Path(source["path"]).resolve(strict=True)
    streams = probe(path)
    video = next(v for v in streams["streams"] if v["codec_type"] == "video")
    duration = float(streams["format"]["duration"])
    if not 2 <= duration <= 620:
        raise ValueError(
            "Для монтажа нужен подготовленный отрывок продолжительностью до десяти минут."
        )
    mode = VOICE_ALIASES[voice_mode]
    has_audio = any(v["codec_type"] == "audio" for v in streams["streams"])
    if not has_audio:
        raise NoTopicHere("В исходной записи нет звука для проверки и перевода реплик.")
    clock = time.monotonic()
    note = progress or (lambda message: None)
    with tempfile.TemporaryDirectory(dir=directory, prefix=".edit-") as tmp:
        scratch = Path(tmp)
        lines = spoken_captions(source)
        if not lines:
            note("Распознаю реплики для перевода")
            wav = scratch / "source.wav"
            run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    *MEDIA_INPUT,
                    "-i",
                    path,
                    "-vn",
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    wav,
                ],
                160,
            )
            lines, _ = transcribe(wav, scratch)
        passages = statements(lines, duration)
        note("Собираю историю и проверяю перевод по источнику")
        title, scenes, quality = select_scenes(
            passages,
            source,
            focus,
            editorial_brief,
            visual_source=path,
            scratch=scratch,
            progress=note,
        )
        theme = select_font(font_style, game, source, scratch, font_rules)
        avatar = safe_avatar(source, scratch)
        credit = clean(
            source.get("channel_handle")
            or source.get("channel_name")
            or source.get("channel")
            or "",
            50,
        )
        if not credit:
            raise NoTopicHere("У источника отсутствует имя канала.")
        if not credit.startswith("@"):
            credit = "@" + credit
        platform = {"youtube": "YouTube", "twitch": "Twitch"}.get(
            source.get("platform"), "Источник"
        )
        base = float(source.get("source_start") or 0)
        timeline = 0.0
        note("Склеиваю выбранные сцены и собираю звуковую дорожку")
        for i, s in enumerate(scenes):
            length = portrait_scene(
                path,
                scratch,
                i,
                s,
                title,
                theme,
                credit,
                platform,
                avatar,
                video["height"] >= video["width"] * 1.3,
                mode,
                has_audio,
            )
            s.update(
                source_start=round(base + s["start"], 3),
                source_end=round(base + s["end"], 3),
                output_start=round(timeline, 3),
                output_end=round(timeline + length, 3),
            )
            timeline += length
        listing = scratch / "parts.txt"
        listing.write_text(
            "".join(f"file 'part-{i}.mp4'\n" for i in range(len(scenes)))
        )
        output = scratch / "clip.mp4"
        run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                listing.name,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                output,
            ],
            60,
            cwd=scratch,
        )
        out = probe(output)
        actual = float(out["format"]["duration"])
        if (
            output.stat().st_size > 48_000_000
            or abs(actual - timeline) > 0.6
            or not any(v["codec_type"] == "audio" for v in out["streams"])
        ):
            raise ValueError(
                "Формат или длительность ролика после склейки не совпали с монтажным листом."
            )
        result = {
            k: source.get(k)
            for k in (
                "platform",
                "channel",
                "channel_name",
                "channel_handle",
                "avatar_url",
                "source_url",
                "kind",
                "published_at",
                "views",
            )
        }
        result.update(
            path=str(directory / "clip.mp4"),
            source_title=clean(source.get("title"), 160),
            title=title,
            source_start=scenes[0]["source_start"],
            source_end=scenes[-1]["source_end"],
            duration=round(actual, 3),
            scenes=scenes,
            transcript=[{k: s[k] for k in ("start", "end", "text")} for s in scenes],
            captions_ru=[s["ru"] for s in scenes],
            quality=quality,
            narration=" ".join(s["ru"] for s in scenes) if mode != "original" else "",
            voice_mode=mode,
            voice={
                "original": "Голос автора",
                "dub_female": "Ирина",
                "dub_male": "Дмитрий",
            }[mode],
            focus=focus,
            basis=quality["reason"],
            edit_selection="source_storyboard",
            font_style=theme[0],
            font=theme[1],
            source_display=credit,
            avatar=bool(avatar),
            source_kind=source.get("source_kind") or source.get("kind"),
            coverage=source.get("scan") or {},
            warnings=[]
            if avatar
            else ["У платформы не удалось получить аватарку канала."],
            timings={"editor": round(time.monotonic() - clock, 2)},
        )
        result = normalize_metadata(result)
        (scratch / "metadata.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2)
        )
        os.replace(output, directory / "clip.mp4")
        os.replace(scratch / "metadata.json", directory / "metadata.json")
        return result


def produce(
    channel_specs,
    workdir,
    *,
    progress=None,
    exclude_urls=(),
    exclude_windows=None,
    voice_mode="dub_male",
    focus="general",
    font_style="auto",
    source_mode="archive",
    game="all",
    editorial_brief="",
    font_rules=None,
):
    from .discovery import discover_and_fetch

    directory = Path(workdir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    excluded = set(exclude_urls or ())
    working_windows = {
        url: list(windows) for url, windows in (exclude_windows or {}).items()
    }
    discover_seconds = 0.0
    for attempt in range(3):
        with tempfile.TemporaryDirectory(dir=directory, prefix=".source-") as tmp:
            start = time.monotonic()
            source = discover_and_fetch(
                channel_specs,
                Path(tmp),
                exclude_urls=excluded,
                exclude_windows=working_windows,
                focus=focus,
                source_mode=source_mode,
                game=game,
                progress=progress,
            )
            discover_seconds += time.monotonic() - start
            try:
                result = edit_source(
                    source,
                    tmp,
                    progress=progress,
                    voice_mode=voice_mode,
                    focus=focus,
                    font_style=font_style,
                    game=game,
                    editorial_brief=editorial_brief,
                    font_rules=font_rules,
                )
                if exclude_windows and source.get("source_kind") == "archive":
                    from .archive import normalize_windows, overlaps

                    blocked = normalize_windows(
                        exclude_windows.get(source["source_url"], ())
                    )
                    if any(
                        overlaps(c["source_start"], c["source_end"], blocked)
                        for c in result.get("scenes", [])
                    ):
                        raise NoTopicHere(
                            "Результат пересекает ранее использованные кадры."
                        )
                result["timings"]["discovery"] = round(discover_seconds, 2)
                result["path"] = str(directory / "clip.mp4")
                # The worker only resumes a render with committed metadata.
                metadata = Path(tmp) / "metadata.json"
                metadata.write_text(json.dumps(result, ensure_ascii=False, indent=2))
                os.replace(Path(tmp) / "clip.mp4", result["path"])
                os.replace(metadata, directory / "metadata.json")
                return result
            except NoTopicHere:
                if attempt == 2:
                    raise
                if source.get("source_kind") == "archive":
                    start = source["source_start"]
                    working_windows.setdefault(source["source_url"], []).append(
                        [start, start + source["duration"]]
                    )
                else:
                    excluded.add(source["source_url"])
                if progress:
                    progress(
                        "Эпизод не прошёл редакторскую проверку. Проверяю другой источник."
                    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("source_json", type=Path)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--voice", choices=sorted(VOICE_ALIASES), default="dub_male")
    cli.add_argument("--focus", choices=sorted(FOCI), default="general")
    cli.add_argument("--font", choices=sorted(FONT_STYLES), default="auto")
    opts = cli.parse_args()
    print(
        edit_source(
            json.loads(opts.source_json.read_text()),
            opts.directory,
            progress=print,
            voice_mode=opts.voice,
            focus=opts.focus,
            font_style=opts.font,
        )["path"]
    )
