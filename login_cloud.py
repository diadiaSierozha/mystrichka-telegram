"""Окремий вхід у Telegram ДЛЯ ХМАРИ (GitHub). Запускає сам користувач, один раз.

Telethon запитає номер телефону, код із Telegram і хмарний пароль (якщо є).
Отриманий ключ сеансу НЕ показується і НЕ зберігається на диску:
він одразу передається в секрет GitHub TG_SESSION через `gh secret set`.
Разом з ним — TG_API_ID, TG_API_HASH (з .env) і BRIDGE_URL, BRIDGE_KEY (з secrets.properties додатка).

Запуск (з папки tg-collector):
  & "C:\\Users\\Адмін\\Documents\\Служіння\\telegram\\.venv\\Scripts\\python.exe" login_cloud.py
"""
import os
import subprocess
import sys

from dotenv import load_dotenv
from telethon.sessions import StringSession
from telethon.sync import TelegramClient

REPO = "diadiaSierozha/mystrichka-telegram"
GH = r"C:\Program Files\GitHub CLI\gh.exe"
ENV = r"C:\Users\Адмін\Documents\Служіння\telegram\.env"
BRIDGE = r"D:\Code.ai\Додатки\digest-hub\app\secrets.properties"

load_dotenv(ENV)
api_id = os.getenv("TG_API_ID", "").strip()
api_hash = os.getenv("TG_API_HASH", "").strip()
if not api_id.isdigit() or not api_hash:
    sys.exit("Немає TG_API_ID / TG_API_HASH у " + ENV)

print("Вхід у Telegram для хмари. Введіть номер (+380...), потім код, що прийде в Telegram.")
client = TelegramClient(StringSession(), int(api_id), api_hash,
                        device_model="Моя стрічка (хмара)", app_version="1.0")
with client:
    me = client.get_me()
    session = client.session.save()


def bridge_secrets():
    """BRIDGE_URL і BRIDGE_KEY з secrets.properties додатка."""
    out = {}
    with open(BRIDGE, encoding="utf-8") as f:
        for line in f:
            k, _, v = line.partition("=")
            if k.strip() in ("BRIDGE_URL", "BRIDGE_KEY") and v.strip():
                out[k.strip()] = v.strip()
    return out


secrets = {"TG_SESSION": session, "TG_API_ID": api_id, "TG_API_HASH": api_hash, **bridge_secrets()}
session = None
ok = True
for name, value in secrets.items():
    r = subprocess.run([GH, "secret", "set", name, "--repo", REPO], input=value, text=True,
                       stdout=subprocess.DEVNULL)
    print(f"  секрет {name}: {'збережено' if r.returncode == 0 else 'ПОМИЛКА'}")
    ok = ok and r.returncode == 0
secrets = None
missing = {"BRIDGE_URL", "BRIDGE_KEY"} - set(bridge_secrets())
if ok and not missing:
    print(f"Готово! Увійшли як {me.first_name}. Усі 5 секретів збережено в GitHub.")
    print("У Telegram → Налаштування → Пристрої з'явиться «Моя стрічка (хмара)».")
else:
    sys.exit("Щось не збереглося (див. вище). Сеанс можна завершити в Telegram → Пристрої.")
