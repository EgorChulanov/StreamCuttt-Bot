"""Install the team's licensed title font for the GTA theme on this Mac."""
import argparse
import json
from pathlib import Path
import re
from install import DEST, write_atomic

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("file",type=Path)
    parser.add_argument("family",help="Название семейства гарнитуры из приложения Шрифты")
    args=parser.parse_args()
    f=args.file.expanduser()
    if f.suffix.lower() not in (".otf",".ttf") or not f.is_file() or not re.fullmatch(r"[\w .-]{1,50}",args.family):
        parser.error("Нужны файл TTF/OTF и название семейства.")
    DEST.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=DEST/("TitleFont"+f.suffix.lower())
    write_atomic(target,f.read_bytes())
    write_atomic(DEST/"branding.json",json.dumps({"file":str(target),"family":args.family}).encode())
    print("Шрифт будет использоваться в теме GTA со следующего задания.")
