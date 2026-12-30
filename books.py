"""Аудіокниги з каналу → закрита папка на Google Диску власника (з 29.12.2026). ЛИШЕ ЧИТАННЯ Telegram.

Раз на тиждень (понеділок від 8:00 за Києвом; рішення «чи час» приймає міст) шукає в каналі нові розділи й передає
їх у закриту бібліотеку плеєра через міст. Назви каналу й книг дає міст — у цьому коді їх немає; у журнал — лише кількості.
Змінні: BOOKS_URL, BOOKS_KEY (секрети GitHub); BOOKS_NOW=1 — перевірити зараз; BOOKS_DRY=1 — лише показати, що знайдено.
"""
import os
import re
import subprocess
import tempfile
import time

import requests

CATALOG = "https://diadiasierozha.github.io/audiobooks/catalog.json"
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}


def call(action, **data):
    r = requests.post(os.environ["BOOKS_URL"], json=dict(data, up=os.environ["BOOKS_KEY"], action=action), timeout=300)
    r.raise_for_status()
    res = r.json()
    if not res.get("ok"):
        raise RuntimeError(f"міст книг: {res.get('error')}")
    return res


def norm(s):
    return re.sub(r"[^а-яіїєґa-z0-9]+", " ", (s or "").lower()).strip()


def parse(name, msg_id, unit):
    """Назва файла → (номер, частина, назва розділу). Без номера — у кінець книги."""
    s = re.sub(r"\.(mp3|wav|m4a|ogg|aac|flac)$", "", name or "", flags=re.I).replace("_", " ")
    s = re.sub(r"[\s.]*\b(mp3|wav)\b\s*$", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip()
    m = re.search(r"(?:розд?[а-яіїє]*|псал[а-яіїє]*|прип[а-яіїє]*)\W{0,3}(\d+)", s, re.I) or re.search(r"(\d+)", s)
    if not m:
        return 10000 + msg_id, 0, s or f"Запис {msg_id}"
    n, part = int(m.group(1)), 0
    # «І, ІІ, V» бувають кирилицею й латинкою упереміш
    p = re.search(r"\(?\s*(?:частина\s*([IІV]+|\d+)|([IІV]+|\d+)\s*частина)\s*\)?", s, re.I)
    if p:
        v = (p.group(1) or p.group(2)).upper().replace("І", "I")
        part = int(v) if v.isdigit() else ROMAN.get(v, 0)
    rest = s[m.end():]
    if p and p.start() >= m.end():
        rest = s[m.end():p.start()] + s[p.end():]
    rest = re.sub(r"^\s*Розділ\b", "", re.sub(r"^\s*\d+\s*$", "", rest), flags=re.I)
    rest = re.sub(r"\s*\(?\d\)?\s*$", "", rest) if re.search(r"\(\d\)\s*$|[?а-яіїє]\s+\d\s*$", rest) else rest
    rest = rest.strip(" .:-—_")
    if not rest and not re.match(r"псал|прип", m.group(0), re.I):   # «Обітниці дітям _ Розділ 5» — назва стоїть перед номером
        before = s[:m.start()].strip(" .:-—_")
        rest = before if len(before.split()) >= 2 else ""
    letters = [c for c in rest if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) > 0.6 * len(letters):
        rest = rest.capitalize()
    title = f"{unit} {n}" + (f", частина {part}" if part else "") + (f". {rest}" if rest else "")
    return n, part, title


def to_mp3(src):
    """wav та інше → mp3 (плеєр зберігає розділи як mp3)."""
    import imageio_ffmpeg
    dst = src + ".mp3"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-b:a", "128k", dst], check=True)
    return dst


def seconds(path):
    import imageio_ffmpeg
    err = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-i", path], capture_output=True).stderr.decode("utf-8", "replace")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0


def download(client, entity, m, tmp, tries=3):
    """Файл із Telegram; після збою — перепідключення й нова спроба. None — не вдалося."""
    for i in range(tries):
        try:
            path = client.download_media(m, file=os.path.join(tmp, f"a{i}" + (m.file.ext or ".mp3")))
            if path and os.path.getsize(path) == m.file.size:
                return path
        except Exception as ex:
            print(f"Книги: файл не завантажився ({type(ex).__name__}), спроба {i + 1}", flush=True)
        time.sleep(10 * (i + 1))
        try:
            client.disconnect()
            client.connect()
            m = client.get_messages(entity, ids=m.id) or m
        except Exception as ex:
            print(f"Книги: перепідключення не вдалося ({type(ex).__name__})", flush=True)
    return None


def upload(path, meta, chapter):
    size = os.path.getsize(path)
    url = call("uploadStart", name=chapter["title"] + ".mp3", size=size, **meta)["url"]
    with open(path, "rb") as f:
        r = requests.put(url, data=f, headers={"Content-Type": "audio/mpeg", "Content-Length": str(size)}, timeout=900)
    r.raise_for_status()
    return call("uploadDone", chapter=dict(chapter, file=r.json()["id"], size=size), **meta).get("added")


def run(client):
    cfg = call("config")
    if not (cfg["due"] or os.getenv("BOOKS_NOW") or os.getenv("BOOKS_DRY")):
        print("Книги: цього тижня вже перевірено")
        return
    entity = client.get_entity(cfg["channel"])
    topics, audio = {}, []
    for m in client.iter_messages(entity, reverse=True):
        a = type(m.action).__name__ if m.action else ""
        if a == "MessageActionTopicCreate":
            topics[m.id] = m.action.title or ""
        elif a == "MessageActionTopicEdit" and m.action.title and m.reply_to:
            topics[m.reply_to.reply_to_msg_id] = m.action.title
        elif m.file and (m.file.mime_type or "").startswith("audio") and not m.voice and m.reply_to:
            top = m.reply_to.reply_to_top_id or m.reply_to.reply_to_msg_id
            audio.append((top, m))
    skip = set(cfg["skip"])
    msgs = {h[1] for h in cfg["have"]}
    nums = {(h[0], h[2], h[3]) for h in cfg["have"]}
    catalog = None
    found = added = failed = 0
    for top, m in audio:
        if top in skip or m.id in msgs or top not in topics:
            continue
        known = cfg["books"].get(str(top))
        name, _, author = (x.strip() for x in topics[top].partition("//"))
        if not known:   # нова гілка: якщо така книга вже є в публічному каталозі плеєра — не дублюємо
            if catalog is None:
                catalog = {norm(b["title"]) for b in requests.get(CATALOG, timeout=60).json()["books"]}
            if norm(name) in catalog:
                continue
        n, part, title = parse(m.file.name or m.file.title, m.id, (known or {}).get("unit") or "Розділ")
        if (top, n, part) in nums:
            continue
        nums.add((top, n, part))
        found += 1
        if os.getenv("BOOKS_DRY"):
            print(top, n, part, "|", title, "|", m.file.name)
            continue
        with tempfile.TemporaryDirectory() as tmp:
            path = download(client, entity, m, tmp)
            if not path:   # Telegram не віддав файл — не зупиняємось, повернемось до нього наступним проходом
                failed += 1
                continue
            if m.file.mime_type != "audio/mpeg":
                path = to_mp3(path)
            dur = m.file.duration or seconds(path)
            if upload(path, {"topic": top, "bookTitle": name, "bookAuthor": author},
                      {"msg": m.id, "n": n, "part": part, "title": title, "dur": round(float(dur), 1)}):
                added += 1
        if os.getenv("BOOKS_VERBOSE"):
            print("додано", top, title, flush=True)
    # Частину не вдалося, але щось додалося → «перевірено» не ставимо: наступний повний прохід дозавантажить і тоді повідомить.
    if not os.getenv("BOOKS_DRY") and not (failed and added):
        call("finish")
    print(f"Книги: нових розділів — {found}, додано — {added}, не вдалося завантажити — {failed}")
    return failed
