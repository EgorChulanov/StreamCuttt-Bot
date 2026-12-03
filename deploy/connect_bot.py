"""Configure a newly deployed, independent studio and its Telegram bot."""
import argparse
import getpass
import hashlib
import os
import tempfile
import json
import re
import secrets
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

def private_file(path, value):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as handle:
        handle.write(value)
        tmp=Path(handle.name)
    tmp.chmod(0o600)
    tmp.replace(path)

def configure(cloud, config, bot_token, owner_id, primary=False):
    origin = urllib.parse.urlsplit(cloud.strip().rstrip("/"))
    if origin.scheme != "https" or not origin.hostname or origin.path or origin.query or origin.fragment or origin.username or origin.password:
        raise ValueError("Нужен публичный HTTPS-адрес своего кабинета.")
    if not re.fullmatch(r"[1-9]\d{2,18}", owner_id):
        raise ValueError("Нужен числовой ID владельца Telegram.")
    def telegram(method, data=None):
        req=urllib.request.Request("https://api.telegram.org/bot"+bot_token+"/"+method,
            headers={"Content-Type":"application/json"},data=json.dumps(data or {}).encode())
        try:
            with urllib.request.urlopen(req, timeout=25) as res: answer=json.load(res)
        except OSError:
            raise ValueError("Telegram не подтвердил запрос "+method+".") from None
        if not answer.get("ok"):
            raise ValueError("Telegram не подтвердил запрос "+method+".")
        return answer["result"]
    me=telegram("getMe")
    actual=telegram("getWebhookInfo").get("url")
    base=origin.geturl()
    store=Path.home()/".config/streamcut-install"/(hashlib.sha256(base.encode()).hexdigest()[:20]+".json")
    receipt=json.loads(store.read_text()) if store.exists() else {}
    if actual and (not receipt or actual!=base+"/api/webhook"):
        raise ValueError("У этого бота уже настроен другой webhook.")
    if receipt and (receipt.get("bot")!=me["username"] or receipt.get("owner")!=owner_id):
        raise ValueError("Для этого адреса сохранена установка другого владельца или бота.")
    support=Path.home()/"Library/Application Support/StreamCut"
    if primary and (support/"cloud-url").exists() and (support/"cloud-url").read_text().strip()!=base:
        raise ValueError("На компьютере подключена другая монтажная.")

    with urllib.request.urlopen(urllib.request.Request(base+"/api/health",headers={"User-Agent":"StreamCut/2.0"}),timeout=20) as r:
        health=json.load(r)
    if health.get("service")!="streamcut" or not health.get("storage") or (health.get("configured") and not receipt):
        raise ValueError("Укажите новую монтажную с привязанным хранилищем R2.")
    if not receipt:
        receipt={"bot":me["username"],"owner":owner_id,"worker":secrets.token_urlsafe(40),"media":secrets.token_urlsafe(40),"hook":secrets.token_urlsafe(38)}
        private_file(store,json.dumps(receipt))
    env={"BOT_TOKEN":bot_token,"OWNER_ID":owner_id,"BOT_USERNAME":me["username"],
         "WORKER_KEY":receipt["worker"],"MEDIA_KEY":receipt["media"],"HOOK_KEY":receipt["hook"]}
    cli=shutil.which("wrangler")
    command=[cli] if cli else ["npx","wrangler"]
    subprocess.run(command+["secret","bulk","--config",str(config)],input=json.dumps(env),text=True,check=True)
    if primary:
        private_file(support/"cloud-url",base)
        private_file(support/"worker-key",receipt["worker"])
    telegram("setWebhook",{"url":base+"/api/webhook","secret_token":env["HOOK_KEY"],"allowed_updates":["message"]})
    telegram("setChatMenuButton",{"menu_button":{"type":"web_app","text":"Монтажная","web_app":{"url":base+"/"}}})
    telegram("setMyCommands",{"commands":[{"command":"start","description":"Открыть монтажную"},{"command":"run","description":"Запустить поиск"},{"command":"status","description":"Проверить монтаж"}]})
    print("Бот @"+me["username"]+" подключён. Для первого Mac получите код в разделе «Связь».")

if __name__ == "__main__":
    p=argparse.ArgumentParser();p.add_argument("--config",type=Path,default=Path(__file__).with_name("wrangler.toml"));p.add_argument("--primary-mac",action="store_true",help="Привязать этот Mac к новой собственной студии");args=p.parse_args()
    try:
        configure(input("HTTPS-адрес своей монтажной: "),args.config,getpass.getpass("Токен нового бота: ").strip(),input("Ваш числовой Telegram ID: ").strip(),args.primary_mac)
    except (ValueError,OSError,subprocess.SubprocessError) as err:
        sys.exit(str(err))
