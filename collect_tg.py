"""Збирач Telegram для «Моєї стрічки» і «Центру пам'яті» — працює в GitHub Actions, ЛИШЕ ЧИТАННЯ.

Читає нові повідомлення з каналів і груп користувача (боти — ні)
і передає їх через міст (Apps Script) на аркуш «Telegram» таблиці «Моя стрічка».
Важливе з них вибирає вже Claude у хмарній рутині (7:00 і 19:00), ключа Telegram він не має.

Нічого не надсилає, не позначає прочитаним, не натискає кнопок, не завантажує файлів.
Тексти повідомлень у журнал (лог GitHub) не виводяться — лише кількості.

Друга частина — «Telegram-розмови» (з 14.12.2026): особисті діалоги з людьми й групи, де була
активність за останні CHAT_DAYS дні, — до CHAT_PER_PRIVATE / CHAT_PER_GROUP останніх повідомлень
(не старших за CHAT_KEEP_DAYS днів) разом з моїми відповідями («я»). Через міст (дія tgChats) вони
йдуть на аркуш «Telegram-розмови» таблиці «Центр пам'яті», щоб будь-яка розмова Claude бачила історію.
Канали, боти, «Збережене», службовий чат Telegram (коди входу) не читаються. Коди підтвердження
й номери карток закриваються «••••» ще тут, до відправлення.

Змінні середовища (секрети GitHub): TG_API_ID, TG_API_HASH, TG_SESSION, BRIDGE_URL, BRIDGE_KEY.
Необов'язково: HOURS — за скільки годин брати канали (типово 3; повтори відсіює міст за ID);
CHAT_DAYS — за скільки днів брати активні розмови (типово 3); CHATS=0 — розмови не збирати;
FRESH_MIN — легкий запуск: лише розмови з новим за стільки хвилин (повний — раз на 2 год або FULL=1);
CHANNELS=0 — не дублювати дописи каналів у «Центр пам'яті» (аркуш «Telegram-канали», дія tgChannels).
NEWS_URL / NEWS_KEY — «Новини Поділля»: новинні замітки з особистих чатів (з фото й колажем) → окрема таблиця (news.py).
"""
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests
from telethon.sessions import StringSession
from telethon.sync import TelegramClient
from telethon.tl.types import Channel, Chat, User

HERE = os.path.dirname(os.path.abspath(__file__))
PER_CHAT = 40        # не більше повідомлень з одного чату за запуск
MAX_TEXT = 1500      # довгі пости обрізаємо
BATCH = 150          # скільки повідомлень за один запит до мосту

# «Telegram-розмови»
CHAT_PER_PRIVATE = 50   # останніх повідомлень з особистого діалогу
CHAT_PER_GROUP = 30     # останніх повідомлень з групи
CHAT_KEEP_DAYS = 14     # старше не беремо (міст теж стирає старше 14 днів)
CHAT_MAX_TEXT = 2000
TELEGRAM_SERVICE = 777000  # службовий чат Telegram з кодами входу — ніколи не читаємо


def load_ids(name):
    ids = set()
    p = os.path.join(HERE, name)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line.lstrip("-").isdigit():
                    ids.add(int(line))
    return ids


def media_mark(m):
    if m.photo:
        return "[фото]"
    if m.video:
        return "[відео]"
    if m.voice:
        return "[голосове]"
    if m.file and m.file.name:
        return f"[файл: {m.file.name}]"
    if m.poll:
        return "[опитування]"
    return ""


def link_for(entity, msg_id):
    uname = getattr(entity, "username", None)
    if isinstance(entity, Channel):
        if uname:
            return f"https://t.me/{uname}/{msg_id}"
        return f"https://t.me/c/{entity.id}/{msg_id}"  # закритий канал/група: відкривається в Telegram
    return ""  # стара звичайна група — прямого посилання немає


def sender_name(m):
    s = m.sender
    if s is None:
        return ""
    if getattr(s, "title", None):
        return s.title
    name = " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x)
    return name  # лише ім'я, без телефону й @username


def collect(client, since, excluded):
    items, chats = [], 0
    for d in client.iter_dialogs():
        e = d.entity
        if d.id in excluded or d.folder_id == 1:  # виключені й архівовані чати пропускаємо
            continue
        if isinstance(e, Channel):
            kind = "канал" if e.broadcast else "група"
        elif isinstance(e, Chat):
            kind = "група"
        else:
            continue  # особисті чати й боти не читаємо
        if d.date and d.date < since:
            continue  # нічого нового
        got = 0
        try:
            for m in client.iter_messages(e, limit=PER_CHAT):
                if m.date < since:
                    break
                if m.action:  # службові («хтось приєднався» тощо)
                    continue
                text = (m.text or "").strip()
                mark = media_mark(m)
                if not text and not mark:
                    continue
                if len(text) > MAX_TEXT:
                    text = text[:MAX_TEXT] + " …[обрізано]"
                items.append({
                    "id": f"{d.id}_{m.id}",
                    "time": m.date.astimezone(timezone.utc).isoformat(),
                    "chat": d.name or "",
                    "kind": kind,
                    "author": sender_name(m) if kind == "група" else "",
                    "text": (mark + " " + text).strip() if mark else text,
                    "link": link_for(e, m.id),
                })
                got += 1
        except Exception as ex:  # один чат не повинен зупиняти весь збір
            print(f"чат пропущено: {type(ex).__name__}")
        if got:
            chats += 1
    items.sort(key=lambda x: x["time"])
    return items, chats


# ---------- «Telegram-розмови»: особисті діалоги й групи ----------

CARD_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")         # номер картки (13–19 цифр)
IBAN_RE = re.compile(r"\bUA\d{2}[ ]?(?:\d[ ]?){25}\b", re.I)
SECRET_WORDS = re.compile(r"код|code|парол|password|pin|пін|otp|підтвердж|подтвержд|верифік|cvv|cvc", re.I)
CODE_RE = re.compile(r"(?<!\d)(?<!\d[.,:/])\d{3,8}(?:[ \-]\d{3,4})?(?!\d)(?![.,:/]\d)")


def mask(text):
    """Закрити номери карток, IBAN і коди підтвердження «••••»."""
    text = IBAN_RE.sub("UA••••", text)
    text = CARD_RE.sub(lambda m: "•••• " + re.sub(r"\D", "", m.group())[-4:], text)
    if SECRET_WORDS.search(text):
        text = CODE_RE.sub("••••", text)
    return text


def media_mark_full(m):
    if m.sticker:
        return "[стікер]"
    if m.video_note:
        return "[відеоповідомлення]"
    if m.contact:
        return "[контакт]"
    if m.geo:
        return "[місце на мапі]"
    return media_mark(m)


def person_name(s):
    if s is None:
        return ""
    if getattr(s, "title", None):
        return s.title
    return " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x)


def collect_chats(client, excluded, days, fresh_min=0):
    """Останні повідомлення особистих діалогів і груп з активністю за [days] днів. Лише читання.
    fresh_min > 0 — легкий запуск: перечитуються лише розмови, де було щось за останні fresh_min хвилин
    (решту вже зібрав попередній повний запуск; повтори відсіює міст)."""
    now = datetime.now(timezone.utc)
    active_since = now - timedelta(days=days)
    if fresh_min > 0:
        active_since = max(active_since, now - timedelta(minutes=fresh_min))
    keep_since = now - timedelta(days=CHAT_KEEP_DAYS)
    items, chats = [], 0
    for d in client.iter_dialogs():
        e = d.entity
        if d.id in excluded or d.folder_id == 1 or d.id == TELEGRAM_SERVICE:
            continue
        if isinstance(e, User):
            if e.bot or e.is_self or e.deleted or getattr(e, "support", False):
                continue  # боти, «Збережене», видалені акаунти, підтримка Telegram
            kind, limit = "особисте", CHAT_PER_PRIVATE
        elif isinstance(e, Chat) or (isinstance(e, Channel) and e.megagroup):
            kind, limit = "група", CHAT_PER_GROUP
        else:
            continue  # канали вже є на аркуші «Telegram» «Моєї стрічки»
        if not d.date or d.date < active_since:
            continue  # давно не було розмови
        got = 0
        try:
            for m in client.iter_messages(e, limit=limit):
                if m.date < keep_since:
                    break
                if m.action:
                    continue
                text = (m.text or "").strip()
                mark = media_mark_full(m)
                if not text and not mark:
                    continue
                if len(text) > CHAT_MAX_TEXT:
                    text = text[:CHAT_MAX_TEXT] + " …[обрізано]"
                if m.out:
                    who = "я"
                elif kind == "особисте":
                    who = d.name or person_name(e)
                else:  # анонімний адмін / допис від імені групи — підпис або назва чату
                    who = person_name(m.sender) or (m.post_author or "") or (d.name or "")
                items.append({
                    "id": f"{d.id}_{m.id}",
                    "time": m.date.astimezone(timezone.utc).isoformat(),
                    "chat": d.name or "",
                    "kind": kind,
                    "author": who,
                    "text": mask((mark + " " + text).strip() if mark else text),
                })
                got += 1
        except Exception as ex:
            print(f"розмову пропущено: {type(ex).__name__}")
        if got:
            chats += 1
    items.sort(key=lambda x: x["time"])
    return items, chats


# Групи, які для користувача так само важливі, як особисті (з 20.12.2026).
PRIORITY_GROUPS = re.compile(r"(?i)(пастор\s*пк|пастори\s+хмельнич|пастори\s+хмельниц)")
UNREAD_MSGS = 4          # скільки останніх непрочитаних повідомлень показати
UNREAD_MAX_TEXT = 500


def collect_unread(client, excluded):
    """Непрочитане в акаунті (з 20.12.2026): особисті розмови з людьми й групи «Пастор ПК» / «Пастори Хмельниччини»,
    де Telegram показує непрочитані (або позначку «непрочитане»). Лише читання — нічого не позначає прочитаним.
    Повертає повний знімок (і порожній — щоб стрічка знала: непрочитаного немає)."""
    out = []
    for d in client.iter_dialogs():
        e = d.entity
        if d.id in excluded or d.id == TELEGRAM_SERVICE:
            continue
        name = d.name or person_name(e)
        if isinstance(e, User):
            if e.bot or e.is_self or e.deleted or getattr(e, "support", False):
                continue
            kind = "особисте"
            if d.folder_id == 1:
                continue  # архів — свідомо відкладене
        elif (isinstance(e, Chat) or (isinstance(e, Channel) and e.megagroup)) and PRIORITY_GROUPS.search(name or ""):
            kind = "група"
        else:
            continue
        marked = bool(getattr(d.dialog, "unread_mark", False))
        if d.unread_count <= 0 and not marked:
            continue
        read_max = getattr(d.dialog, "read_inbox_max_id", 0) or 0
        msgs = []
        try:
            for m in client.iter_messages(e, limit=max(UNREAD_MSGS, 1) * 3):
                if m.out or m.action:
                    continue
                if m.id <= read_max and not marked:
                    break
                text = (m.text or "").strip()
                mark = media_mark_full(m)
                text = (mark + " " + text).strip() if mark else text
                if not text:
                    continue
                if len(text) > UNREAD_MAX_TEXT:
                    text = text[:UNREAD_MAX_TEXT] + " …"
                who = name if kind == "особисте" else (person_name(m.sender) or m.post_author or name)
                msgs.append({"time": m.date.astimezone(timezone.utc).isoformat(), "author": who,
                             "text": mask(text), "id": f"{d.id}_{m.id}"})
                if len(msgs) >= UNREAD_MSGS:
                    break
        except Exception as ex:
            print(f"непрочитане: розмову пропущено ({type(ex).__name__})")
        if not msgs:
            continue
        out.append({"chat": name or "", "kind": kind, "count": max(d.unread_count, len(msgs)),
                    "time": msgs[0]["time"], "id": msgs[0]["id"], "msgs": msgs})
    return out


def send_unread(items):
    """Знімок непрочитаного — одним запитом (міст замінює попередній знімок)."""
    url, key = os.environ["BRIDGE_URL"], os.environ["BRIDGE_KEY"]
    r = requests.post(url, json={"key": key, "action": "tgUnread", "items": items[:40],
                                 "checked": datetime.now(timezone.utc).isoformat()}, timeout=120)
    r.raise_for_status()
    res = r.json()
    if not res.get("ok"):
        print(f"Непрочитане: міст відповів {res.get('error')} (ймовірно, ще не оновлений)")
        return False
    return True


def send(items, action="tgAdd"):
    url, key = os.environ["BRIDGE_URL"], os.environ["BRIDGE_KEY"]
    added = 0
    for i in range(0, len(items), BATCH):
        r = requests.post(url, json={"key": key, "action": action, "items": items[i:i + BATCH]}, timeout=120)
        r.raise_for_status()
        res = r.json()
        if not res.get("ok"):
            sys.exit(f"міст відповів помилкою: {res.get('error')}")
        added += int(res.get("added", 0))
    return added


def main():
    hours = float(os.getenv("HOURS") or 3)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    excluded = load_ids("exclude.txt")
    session = StringSession(os.environ["TG_SESSION"])
    with TelegramClient(session, int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"]) as client:
        if not client.is_user_authorized():
            sys.exit("Вхід у Telegram недійсний: потрібно заново запустити login_cloud.py")
        items, chats = collect(client, since, excluded)
        conv, conv_chats = [], 0
        do_chats = os.getenv("CHATS", "1") != "0"
        chat_days = float(os.getenv("CHAT_DAYS") or 3)
        # Запуск кожні 15 хв — легкий (лише розмови з новим за FRESH_MIN хв); раз на 2 години (парна година UTC,
        # перші 30 хв) або з FULL=1 — повний, щоб нічого не загубилося, якщо GitHub пропустив якийсь запуск.
        now = datetime.now(timezone.utc)
        fresh_min = float(os.getenv("FRESH_MIN") or 0)
        if os.getenv("FULL") == "1" or (now.hour % 2 == 0 and now.minute < 30):
            fresh_min = 0
        if do_chats:
            conv, conv_chats = collect_chats(client, excluded, chat_days, fresh_min)
        # Непрочитане (особисті + «Пастор ПК», «Пастори Хмельниччини») — щоразу, кожні 15 хв (з 20.12.2026).
        unread = None
        if os.getenv("UNREAD", "1") != "0":
            try:
                unread = collect_unread(client, excluded)
            except Exception as ex:
                print(f"Непрочитане: помилка ({type(ex).__name__})")
        # «Новини Поділля» (з 17.12.2026): новинні замітки з особистих чатів → окрема таблиця (news.py)
        if os.getenv("NEWS_URL") and os.getenv("NEWS_KEY"):
            try:
                import news
                news.run(client, excluded)
            except Exception as ex:
                print(f"Новини: помилка ({type(ex).__name__}: {str(ex)[:120]})")
        # Аудіокниги (з 29.12.2026): раз на тиждень нові розділи → закрита бібліотека плеєра (books.py); питаємо міст лише на повних проходах
        if fresh_min == 0 and os.getenv("BOOKS_URL") and os.getenv("BOOKS_KEY"):
            try:
                import books
                books.run(client)
            except Exception as ex:
                print(f"Книги: помилка ({type(ex).__name__})")
    added = send(items) if items else 0
    print(f"За {hours:g} год: чатів з новим — {chats}, повідомлень — {len(items)}, нових у таблиці — {added}")
    # ті самі дописи каналів — ще й у «Центр пам'яті», аркуш «Telegram-канали» (з 15.12.2026)
    chan = [{k: v for k, v in it.items() if k != "author"} for it in items if it["kind"] == "канал"]
    if chan and os.getenv("CHANNELS", "1") != "0":
        for it in chan:
            it["text"] = mask(it["text"])
        print(f"Канали в Центр пам'яті: дописів — {len(chan)}, нових у таблиці — {send(chan, 'tgChannels')}")
    if unread is not None:
        try:
            ok = send_unread(unread)
        except Exception as ex:
            ok = False
            print(f"Непрочитане: не надіслано ({type(ex).__name__})")
        print(f"Непрочитане: розмов — {len(unread)}" + ("" if ok else " (не прийнято)"))
    if do_chats:
        conv_added = send(conv, "tgChats") if conv else 0
        scope = f"з новим за {fresh_min:g} хв" if fresh_min else f"за {chat_days:g} дн. (повний)"
        print(f"Розмови {scope}: чатів — {conv_chats}, повідомлень — {len(conv)}, нових у таблиці — {conv_added}")


if __name__ == "__main__":
    main()
