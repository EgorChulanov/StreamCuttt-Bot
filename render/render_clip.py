#!/usr/bin/env python3
"""Вырезать вертикальный клип по таймкодам, при необходимости вшить SRT."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


LOCAL_VIDEO_INPUT = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi"]


def timestamp(value):
    try:
        parts = [float(part) for part in value.split(":")]
        if len(parts) > 3 or any(not math.isfinite(p) or p < 0 for p in parts):
            raise ValueError
        if any(p >= 60 for p in parts[1:]):
            raise ValueError
        return sum(part * 60 ** index for index, part in enumerate(reversed(parts)))
    except ValueError:
        raise argparse.ArgumentTypeError("Ожидается число секунд или ЧЧ:ММ:СС.") from None


def pick_encoder(captions):
    candidates = [os.environ.get("FFMPEG")] if os.environ.get("FFMPEG") else ["ffmpeg"]
    try:
        import imageio_ffmpeg
        if not os.environ.get("FFMPEG"):
            candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except ImportError:
        pass
    for candidate in candidates:
        binary = shutil.which(candidate)
        if not binary:
            continue
        if captions:
            filters = subprocess.check_output([binary, "-hide_banner", "-filters"], text=True)
            if not any(line.split()[1:2] == ["subtitles"] for line in filters.splitlines()):
                continue
        return binary
    raise ValueError("Нужен FFmpeg с libx264, для субтитров также с фильтром subtitles (libass).")


def render(args):
    source = args.source.resolve(strict=True)
    target = args.output.resolve()
    if target.suffix.lower() != ".mp4":
        raise ValueError("Выходной файл должен иметь расширение .mp4.")
    if target.exists():
        raise ValueError("Выходной файл уже существует. Укажи новое имя.")
    if not 0 <= args.start < args.end:
        raise ValueError("Конец фрагмента должен быть позже начала.")
    probe = subprocess.check_output(
        ["ffprobe", "-v", "error", *LOCAL_VIDEO_INPUT, "-select_streams", "V:0", "-show_entries",
         "format=duration:stream=index,duration", "-of", "json", str(source)], text=True)
    metadata = json.loads(probe)
    if not metadata.get("streams"):
        raise ValueError("В файле нет видеодорожки.")
    duration = float(metadata["streams"][0].get("duration", metadata["format"].get("duration", "nan")))
    if math.isfinite(duration) and args.end > duration + 0.001:
        raise ValueError(f"Конец фрагмента выходит за длительность видео ({duration:.3f} с).")

    encoder = pick_encoder(args.srt)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tempdir:
        work = Path(tempdir)
        aspect = "gt(dar,9/16)"
        filters = (f"scale='if({aspect},ceil(1280*dar/2)*2,720)'"
                   f":'if({aspect},1280,ceil(720/dar/2)*2)',setsar=1,crop=720:1280")
        if args.srt:
            shutil.copyfile(args.srt, work / "captions.srt")
            style = ("FontName=Arial,FontSize=16,Bold=1,Outline=1,Shadow=0,"
                     "OutlineColour=&H00241B22,MarginV=28")
            filters += f",subtitles=captions.srt:charenc=UTF-8:force_style='{style}'"
        output = work / "result.mp4"
        subprocess.run(
            [encoder, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
             "-ss", str(args.start), *LOCAL_VIDEO_INPUT, "-i", str(source), "-t", str(args.end - args.start),
             "-map", "0:V:0", "-map", "0:a:0?", "-vf", filters, "-c:v", "libx264",
             "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-b:a", "128k", "-movflags", "+faststart", str(output)],
            cwd=work, check=True)
        os.link(output, target)
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Исходное видео")
    parser.add_argument("output", type=Path, help="Новый MP4")
    parser.add_argument("--start", required=True, type=timestamp)
    parser.add_argument("--end", required=True, type=timestamp)
    parser.add_argument("--srt", type=Path, help="UTF-8 SRT, отсчёт от начала клипа")
    try:
        render(parser.parse_args())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Монтаж прерван. {error}\n")
