"""Install the worker's private audio environment and its two compact models."""

import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(os.getenv("STREAMCUT_MODELS", Path.home() / ".cache/streamcutt"))
PIPER_URL = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/dmitri/medium/"
)
ASR_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
OCR_URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/"
MODELS = [
    (
        "ocr/rus.traineddata",
        OCR_URL + "rus.traineddata",
        "e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225",
    ),
    (
        "ocr/eng.traineddata",
        OCR_URL + "eng.traineddata",
        "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
    ),
    (
        "voices/ru_RU-dmitri-medium.onnx",
        PIPER_URL + "ru_RU-dmitri-medium.onnx",
        "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a",
    ),
    (
        "voices/ru_RU-dmitri-medium.onnx.json",
        PIPER_URL + "ru_RU-dmitri-medium.onnx.json",
        "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09",
    ),
    (
        "voices/ru_RU-irina-medium.onnx",
        PIPER_URL.replace("/dmitri/", "/irina/") + "ru_RU-irina-medium.onnx",
        "8ff38212d23da300bbe3705c645e6e5b9475f0bfde01558eb17813e22acaaaaa",
    ),
    (
        "voices/ru_RU-irina-medium.onnx.json",
        PIPER_URL.replace("/dmitri/", "/irina/") + "ru_RU-irina-medium.onnx.json",
        "c2ec28bb38e2b59e93b959b3e40348c1afebbd272f30fed5d41205d08e98a9d7",
    ),
    (
        "asr/base.bin",
        ASR_URL + "ggml-base-q5_1.bin",
        "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898",
    ),
]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install_models():
    for relative, url, checksum in MODELS:
        dst = ROOT / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_file() and digest(dst) == checksum:
            continue
        with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as temp:
            partial = Path(temp.name)
        try:
            with (
                urllib.request.urlopen(url, timeout=60) as response,
                partial.open("wb") as output,
            ):
                shutil.copyfileobj(response, output)
            if digest(partial) != checksum:
                raise RuntimeError(f"Контрольная сумма файла {relative} изменилась.")
            os.replace(partial, dst)
        finally:
            partial.unlink(missing_ok=True)


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    runtime = ROOT / "voice-env"
    if not (runtime / "bin/python").exists():
        subprocess.run(["uv", "venv", "--python", "3.11", runtime], check=True)
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            runtime / "bin/python",
            "piper-tts==1.8.0",
            "imageio-ffmpeg==0.8.2",
        ],
        check=True,
    )
    install_models()
    print(ROOT)
