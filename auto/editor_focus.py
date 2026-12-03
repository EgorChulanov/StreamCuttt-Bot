"""Ground a thematic cut in specific timed source evidence."""

import math
import os
import re
import shutil
import subprocess
from pathlib import Path

FOCI = {"general", "secrets"}
TOPIC = re.compile(
    r"пасхалк|пасхалоч|секрет(?:н|а|ы|е|у|ов|ом|\b)|тайник|скрыт(?:ая|ый|ое|ую|ые)"
    r"|спрятан|отсылк|easter[ -]+eggs?|\bsecrets?\b|hidden (?:room|level|area|message|detail|reference|ending|door|passage)"
    r"|скрыва(?:ется|ют)|неожиданн(?:ая|ый|ое) (?:деталь|поворот|сюрприз)|surprise reveal",
    re.IGNORECASE,
)
GTA6 = re.compile(
    r"(?:gta|гта|grand theft auto)\s*[-:]?\s*(?:vi\b|6|шест)", re.IGNORECASE
)
RUMOUR = re.compile(
    r"rumou?r|theor|maybe|supposed|unconfirmed|might be|слух|теори|якобы|возможно|верси[яию]|гипотез",
    re.IGNORECASE,
)


class NoTopicHere(ValueError):
    pass


GENERIC_WORDS = {
    "grand",
    "theft",
    "auto",
    "gta",
    "гта",
    "vice",
    "city",
    "secret",
    "hidden",
    "details",
    "detail",
    "boss",
    "fight",
    "easter",
    "eggs",
    "egg",
    "reveal",
    "guide",
    "how",
    "get",
    "gaming",
    "game",
    "watch",
    "this",
    "that",
    "find",
    "with",
    "from",
    "what",
    "only",
    "also",
    "your",
    "and",
    "the",
    "new",
    "это",
    "этой",
    "пасхалка",
    "секрет",
    "игры",
    "секреты",
    "подробности",
    "игра",
    "видео",
    "найди",
    "найти",
    "показываем",
}
PROMO = re.compile(
    r"thanks for watching|for more .*(?:tips|guides)|check out our|keep it here on|подписывай|смотрите больше|ссылк. в описании",
    re.IGNORECASE,
)


def content_words(text):
    return {
        word.rstrip("s") if word.isascii() and len(word) > 4 else word
        for word in re.findall(r"[a-zа-яё]{3,}", text.lower())
        if word not in GENERIC_WORDS
    }


def focus_marker(source, segments, duration):
    source_text = " ".join(
        str(source.get(key) or "") for key in ("title", "description")
    )
    supplied = source.get("topic_evidence") or {}
    source_text += " " + str(supplied.get("excerpt", ""))
    if not TOPIC.search(source_text):
        raise NoTopicHere(
            "В заголовке и описании источника нет упоминания скрытой детали."
        )
    anchors = content_words(
        str(source.get("title", "")) + " " + str(supplied.get("excerpt", ""))
    )
    timed = [p for p in segments if not PROMO.search(p["text"])]
    # Require a pair of distinctive source words inside one short spoken passage.
    # This also finds the explanation before the common outro that repeats "easter eggs".
    best = None
    best_score = 0
    for i, part in enumerate(timed):
        passage = [p for p in timed[i : i + 3] if p["end"] - part["start"] <= 10.5]
        if not passage:
            continue
        quote = " ".join(p["text"] for p in passage)
        shared = anchors & content_words(quote)
        score = len(shared) * 2 + int(bool(TOPIC.search(quote)))
        if len(shared) >= 2 and score > best_score:
            best_score = score
            best = {
                "kind": "speech",
                "at": (part["start"] + passage[-1]["end"]) / 2,
                "excerpt": quote[:260],
                "matched_words": sorted(shared),
                "source_label": supplied,
            }
    if best:
        return best
    for part in timed:
        if TOPIC.search(part["text"]):
            return {
                "kind": "speech",
                "at": (part["start"] + part["end"]) / 2,
                "excerpt": part["text"],
                "source_label": supplied,
            }
    anchor = source.get("topic_anchor") or supplied
    if (
        anchor.get("field") in {"chapter", "captions"}
        and TOPIC.search(str(anchor.get("excerpt", "")))
        and not PROMO.search(str(anchor.get("excerpt", "")))
    ):
        try:
            absolute = anchor["start"] if "start" in anchor else anchor["start_time"]
            at = float(absolute) - float(source.get("source_start") or 0)
        except (KeyError, TypeError, ValueError):
            at = -1
        if 0 <= at < duration:
            return {
                "kind": anchor["field"],
                "at": at,
                "excerpt": str(anchor["excerpt"]),
                "source_label": supplied,
            }
    return None


def read_screen_marker(source_path, scratch, duration):
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return None
    data_dir = (
        Path(os.getenv("STREAMCUT_MODELS", Path.home() / ".cache/streamcutt")) / "ocr"
    )
    extra = (
        ["--tessdata-dir", str(data_dir)]
        if (data_dir / "eng.traineddata").exists()
        else []
    )
    langs = subprocess.run(
        [tesseract, *extra, "--list-langs"],
        capture_output=True,
        text=True,
        timeout=12,
        check=False,
    ).stdout.splitlines()
    languages = "+".join(l for l in ("rus", "eng") if l in langs)
    if not languages:
        return None
    interval = max(1.0, duration / 9.0)
    # Individual timestamp seeks avoid ingesting a complete VOD for OCR.
    for index in range(9):
        at = min(duration - 0.05, (index + 0.5) * interval)
        image = scratch / "focus-frame.png"
        shot = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-nostdin",
                "-ss",
                str(at),
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(source_path),
                "-vf",
                "scale='min(1000,iw)':-2",
                "-frames:v",
                "1",
                str(image),
            ],
            check=False,
            capture_output=True,
            timeout=12,
        )
        if shot.returncode or not image.is_file():
            continue
        ocr = subprocess.run(
            [tesseract, str(image), "stdout", *extra, "-l", languages, "--psm", "11"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        for line in ocr.stdout.splitlines():
            if TOPIC.search(line):
                return {
                    "kind": "screen_text",
                    "at": round(at, 2),
                    "excerpt": line.strip()[:160],
                }
    return None


def theme_bounds(marker, duration, start, end):
    at = max(0.0, min(duration, float(marker["at"])))
    if duration <= 32:
        return 0.0, duration
    if all(math.isfinite(n) for n in (start, end)) and start + 2 <= at <= end - 2:
        return start, end
    begin = min(max(0.0, at - 8), max(0.0, duration - 28))
    return begin, min(duration, begin + 28)


def character_comparison(quote):
    """Report an explicit comparison, preserving both names and the object."""
    names = re.search(
        r"\b(?:like|как (?:у )?)\s*([A-ZА-ЯЁ][a-zа-яё]{2,20})\s+(?:and|и)\s+([A-ZА-ЯЁ][a-zа-яё]{2,20})\b",
        quote,
    )
    if not names:
        return None
    spelling = {
        "Mario": ("Марио", "Марио"),
        "Luigi": ("Луиджи", "Луиджи"),
        "Sonic": ("Соник", "Соника"),
        "Link": ("Линк", "Линка"),
    }
    (a, ag), (b, bg) = (spelling.get(x, (x, x)) for x in names.groups())
    if re.search(r"\bhats?\b|\bcaps?\b|кепк|шляп", quote, re.IGNORECASE):
        return (
            f"Кепки как у {ag} и {bg}",
            f"По словам автора, похожие кепки носят {a} и {b}.",
        )
    return (
        f"Сравнение с героями {a} и {b}",
        f"В разборе автор называет двух персонажей. Это {a} и {b}.",
    )


# Concrete objects have stable translations. Use them to retain important nouns
# when the model paraphrases away the actual topic (e.g. by repeating creator banter).
GAME_OBJECTS = (
    (r"ghost ship|призрачн\w* кораб", "призрачный корабль"),
    (r"lighthouse|маяк", "маяк"),
    (r"\bknife|\bнож", "нож"),
    (r"secret door|hidden door|тайн\w* двер", "скрытую дверь"),
    (r"treasure chest|сундук", "сундук"),
    (r"secret passage|потайн\w* ход", "тайный ход"),
    (r"\bstatue|стату[яию]", "статую"),
    (r"\bnotebook|блокнот", "блокнот"),
    (r"\bmask\b|маск[ау]", "маску"),
    (r"\bcave\b|пещер[ау]", "пещеру"),
    (r"\bhelmet|шлем", "шлем"),
    (r"\btower\b|башн[юя]", "башню"),
    (r"golden key|золот\w* ключ", "золотой ключ"),
)


def shared_objects(quoted, title):
    nouns = [
        (m.start(), word)
        for expr, word in GAME_OBJECTS
        if re.search(expr, title, re.IGNORECASE)
        and (m := re.search(expr, quoted, re.IGNORECASE))
    ]
    words = [word for _, word in sorted(nouns)][:3]
    if len(words) < 2:
        return ""
    connected = ", ".join(words[:-1]) + " и " + words[-1]
    return connected


def theme_copy(source, marker, observation, paraphrase=""):
    source_text = " ".join(
        (
            str(source.get("title", "")),
            str((source.get("topic_evidence") or {}).get("excerpt", "")),
            marker["excerpt"],
        )
    )
    game = " в GTA VI" if GTA6.search(source_text) else ""
    title = "Версия автора о скрытой детали" + game
    if re.search(r"пасхал|easter[ -]+egg|отсылк", source_text, re.IGNORECASE):
        title = "Возможная отсылка" + game
        intro = "Автор разбирает возможную отсылку" + game + "."
    else:
        intro = "Автор делится версией о скрытой детали" + game + "."
    if marker["kind"] == "screen_text":
        intro = "В кадре появляется надпись о возможной скрытой детали" + game + "."
    if game:
        title = "Версия автора о GTA VI"
        intro = "Автор ролика связывает скрытую деталь с Джи-ти-эй шесть. Пока это его версия."
        if marker["kind"] == "screen_text":
            intro = "В ролике есть надпись о скрытой детали. Связь с Джи-ти-эй шесть указывает автор."
    invalid_claim = re.compile(
        r"[?!]|доказ|подтвержд|официал|действительно|точно|разработчик|создател|несомнен|единственн",
        re.IGNORECASE,
    )
    detail = paraphrase.strip().strip(" «».!?")
    if re.search(
        r"each other|one another", marker["excerpt"], re.IGNORECASE
    ) and re.search(r"сво|собствен", detail, re.IGNORECASE):
        detail = ""
    if (
        marker["kind"] in {"speech", "captions"}
        and 3 <= len(detail.split()) <= 17
        and len(re.findall(r"[А-Яа-яЁё]", detail)) >= 10
        and not invalid_claim.search(detail)
        and not GTA6.search(detail)
        and not re.search(
            "автор|рассказчик|говорится|цитате|видео", detail, re.IGNORECASE
        )
    ):
        intro = "По версии автора, " + detail[0].lower() + detail[1:] + "."
        observation = ""
    # Only append a concrete, short observation. Interpretations stay attributed.
    if (
        observation
        and len(observation.split()) <= 12
        and len(re.findall(r"[А-Яа-яЁё]", observation)) >= 8
        and not TOPIC.search(observation)
        and not GTA6.search(observation)
        and not RUMOUR.search(observation)
        and not re.search(
            r"[?]|доказ|подтвержд|официал|действительно|точно|разработчик|создател",
            observation,
            re.IGNORECASE,
        )
    ):
        intro += " " + observation.strip()
    if marker["kind"] in {"speech", "captions"}:
        objects = shared_objects(
            marker["excerpt"],
            str(source.get("title", ""))
            + " "
            + str((source.get("topic_evidence") or {}).get("excerpt", "")),
        )
        if objects:
            title = objects
            for obj, subject in (
                ("скрытую дверь", "скрытая дверь"),
                ("статую", "статуя"),
                ("башню", "башня"),
                ("маску", "маска"),
                ("пещеру", "пещера"),
            ):
                title = title.replace(obj, subject)
            title = title[:1].upper() + title[1:]
            intro = f"Автор связывает {objects} с одной возможной пасхалкой."
    comparison = (
        character_comparison(marker["excerpt"])
        if marker["kind"] in {"speech", "captions"}
        else ""
    )
    if comparison:
        title, intro = comparison
    if marker["kind"] == "speech":
        basis = "Автор обсуждает тему в речи"
    elif marker["kind"] == "captions":
        basis = "Субтитры источника упоминают тему"
    elif marker["kind"] == "chapter":
        basis = "Название главы указывает на тему"
    else:
        basis = "Надпись в кадре указывает на тему"
    return title, intro, f"{basis}: «{marker['excerpt'][:150]}»."
