"""Prepare private Nodul import files with fresh webhook paths."""
from pathlib import Path
import json
import os
import sys
import uuid


def main():
    root = Path(__file__).resolve().parent
    scenarios = {}
    for name in ("editor.json", "review.json"):
        scenario = json.loads((root / name).read_text(encoding="utf-8"))
        trigger_path, = (
            param["value"] for node in scenario["nodes"] for param in node["params"]
            if param["key"] == "path"
        )
        path = str(uuid.uuid4())
        trigger_path.update(string=path, text=path)
        scenarios[name] = json.dumps(scenario, ensure_ascii=False, indent=2) + "\n"

    target = root / "private"
    try:
        target.mkdir(mode=0o700)
    except FileExistsError:
        sys.exit("Папка nodul/private уже существует. В ней лежат файлы для импорта. "
                 "Чтобы получить новые адреса, перенесите её в защищённое место и повторите команду.")
    for name, data in scenarios.items():
        fd = os.open(target / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(data)
    print("Файлы для импорта готовы в nodul/private.")


if __name__ == "__main__":
    main()
