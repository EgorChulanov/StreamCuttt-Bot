"""Install the renderer and optionally enable its per-user background service."""

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

LABEL = "ru.streamcut.mac-worker"
PROJECT = Path(__file__).resolve().parents[1]
IS_LINUX = sys.platform.startswith("linux")
DEST = (Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "StreamCut"
        if IS_LINUX else Path.home() / "Library/Application Support/StreamCut")
AGENTS = Path.home() / "Library/LaunchAgents"


def write_atomic(destination, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        staged = Path(handle.name)
        handle.write(data)
    staged.chmod(mode)
    os.replace(staged, destination)


def systemd_arg(value, *, expand_variables=True):
    raw = str(value)
    raw = (raw.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
           .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    if expand_variables:
        raw = raw.replace("$", "$$")
    return '"' + raw + '"'


def install_linux(runtime):
    unit_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    # Services start without a login shell. Preserve the discovered media tools' paths.
    binaries = ("brew", "ollama", "whisper-cli", "ffmpeg", "yt-dlp", "node", "tesseract")
    paths = [str(Path(p).parent) for name in binaries if (p := shutil.which(name))]
    paths.extend([str(Path.home() / ".local/bin"), "/usr/local/bin", "/usr/bin", "/bin"])
    path_value = ":".join(dict.fromkeys(paths))
    command = " ".join([systemd_arg(sys.executable), "-B", systemd_arg(runtime / "worker/service.py"),
                        "--config", systemd_arg(DEST)])
    unit = ("[Unit]\nDescription=StreamCut render queue\n"
            "[Service]\nType=oneshot\nTimeoutStartSec=infinity\nUMask=0077\n"
            f"Environment={systemd_arg('PATH=' + path_value, expand_variables=False)}\nExecStart={command}\n")
    timer = ("[Unit]\nDescription=Poll the StreamCut render queue\n"
             "[Timer]\nOnStartupSec=15s\nOnUnitInactiveSec=60s\nAccuracySec=3s\n"
             "[Install]\nWantedBy=timers.target\n")
    write_atomic(unit_dir / "streamcut.service", unit.encode())
    write_atomic(unit_dir / "streamcut.timer", timer.encode())
    if shutil.which("systemd-analyze"):
        subprocess.run(
            ["systemd-analyze", "--user", "verify", unit_dir / "streamcut.service",
             unit_dir / "streamcut.timer"], check=True
        )
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "streamcut.timer"], check=True)
    print("Исполнитель подключён. Состояние доступно в systemctl --user status streamcut.timer")


def install(enable):
    os.umask(0o077)
    runtime = DEST / "runtime"
    for folder in (
        DEST,
        runtime,
        runtime / "worker",
        runtime / "auto",
        DEST / "logs",
    ):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(
        runtime / "worker" / "service.py",
        (PROJECT / "worker" / "service.py").read_bytes(),
    )
    for source in (PROJECT / "auto").glob("*.py"):
        if not source.name.startswith("test_"):
            write_atomic(runtime / "auto" / source.name, source.read_bytes())
    for asset in (PROJECT / "auto").rglob("*"):
        rel = asset.relative_to(PROJECT / "auto")
        if asset.is_file() and (rel.parts[0] == "assets" or rel.name == "archive_catalog.json"):
            output = runtime / "auto" / rel
            output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_atomic(output, asset.read_bytes())
    if enable:
        for name in ("worker-key", "cloud-url"):
            if not (DEST / name).is_file() or not (DEST / name).stat().st_size:
                sys.exit("Нет конфигурации " + name)
    if IS_LINUX:
        if enable:
            install_linux(runtime)
        return
    paths = [
        str(Path.home() / ".local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    config = {
        "Label": LABEL,
        "ProgramArguments": [
            sys.executable,
            "-B",
            str(runtime / "worker" / "service.py"),
        ],
        "RunAtLoad": True,
        "StartInterval": 60,
        "ThrottleInterval": 30,
        "ProcessType": "Standard",
        "WorkingDirectory": str(runtime),
        "EnvironmentVariables": {
            "PATH": ":".join(paths),
            "PYTHONUNBUFFERED": "1",
            "LANG": "en_US.UTF-8",
        },
        "StandardOutPath": str(DEST / "logs" / "worker.log"),
        "StandardErrorPath": str(DEST / "logs" / "worker.log"),
    }
    if not enable:
        print(f"Runtime prepared: {runtime}")
        return
    AGENTS.mkdir(parents=True, exist_ok=True, mode=0o700)
    plist = AGENTS / (LABEL + ".plist")
    encoded = plistlib.dumps(config)
    domain = "gui/" + str(os.getuid())
    target = domain + "/" + LABEL
    loaded = (
        subprocess.run(["launchctl", "print", target], capture_output=True).returncode
        == 0
    )
    if loaded and plist.exists():
        current = plistlib.loads(plist.read_bytes())
        args = current.get("ProgramArguments", [])
        if args and Path(args[0]).is_file() and args[1:] == config["ProgramArguments"][1:]:
            config["ProgramArguments"][0] = args[0]
            encoded = plistlib.dumps(config)
    if loaded and (not plist.exists() or plist.read_bytes() != encoded):
        sys.exit(
            "Параметры уже запущенного агента отличаются. Сначала завершите текущий рендер."
        )
    write_atomic(plist, encoded)
    subprocess.run(["launchctl", "enable", target], check=True)
    if not loaded:
        subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
    print(f"LaunchAgent установлен: {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true")
    install(parser.parse_args().enable)
