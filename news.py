"""Новини Поділля — частина збирача Telegram (з 17.12.2026). ЛИШЕ ЧИТАННЯ.

Люди надсилають новини своїх громад в особисті повідомлення. Цей модуль у тому самому з'єднанні Telegram:
  1. переглядає особисті діалоги з активністю за NEWS_HOURS годин;
  2. бере вхідні повідомлення, схожі на новинну замітку (довгий текст + «новинні» слова);
  3. додає фото саме цього тексту: свій альбом, своє фото з підписом, фото без підпису — найближчому
     за часом тексту (для пересланого — за часом оригіналу); сумнівне — з позначкою «перевірте фото»;
  4. робить колаж для Viber (Pillow);
  5. передає все в міст таблиці «Новини Поділля» (дія newsAdd). Що це справді новина і як її переписати,
     вирішує вже хмарна routine Claude за правилами; рішення редактора («Не новина») вчать її далі.

Нічого не надсилає, не позначає прочитаним. У журнал GitHub — лише кількості.
Змінні: NEWS_URL, NEWS_KEY (секрети GitHub); NEWS_HOURS (типово 24). Довжина тексту не важлива — ознаки: слова-події, громада, назви міст Поділля.

З 22.12.2026 — ще й робочі групи (GROUPS нижче, напр. «ВДС Поділля»): двічі на день (о 9 і 19 за Києвом)
повідомлення, схожі на звіт про захід, ідуть у таблицю зі статусом «кандидат» — це ще не новина:
користувач спершу питає автора (кнопки «До повідомлення» / «Написати автору» в додатку), а тоді натискає
«Це новина» (статус «нове» → редактор переписує) або «Не новина».
"""
import base64
import io
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from zoneinfo import ZoneInfo

from telethon.tl.types import User

try:
    from PIL import Image, ImageOps
except ImportError:  # без Pillow — без фото, але новини йдуть
    Image = None

# Сильні ознаки новини: досить одного слова, довжина не важлива (буває 1–2 слова від служителя).
STRONG = re.compile(
    r"відбул|відбув|відбудет|провел|провод|служін|служен|богослуж|хрещ|громад|церкв|конференц|"
    r"захід|заход|фестивал|табір|табор|концерт|слідопит|дружболанд|євангел|запрошуєм",
    re.I)
# Міста й села Поділля (Хмельниччина, Вінниччина) — назва місця теж ознака.
PLACES = re.compile(
    r"Хмельницьк|Вінниц|Шепетівк|Полонн|Кам.янц|Кам.янець|Старокостянтин|Нетішин|Славут|Ізяслав|Красил|"
    r"Волочиськ|Летичів|Деражн|Дунаївц|Городк|Городок|Жмеринк|Могилів|Козятин|Гайсин|Ладижин|Тульчин|"
    r"Хмільник|Калинівк|Ямпол|Ямпіл|Немирів|Бершад|Роговичі|Теофіпол|Чемерівц|Віньковц|Ярмолинц|Погребищ",
    re.I)
# Слабкі ознаки: потрібно два різних слова або фото поруч.
WORDS = re.compile(
    r"зустріч|свят|діт|учасник|волонтер|програм|клуб|ярмар|молод|жіно|сімей|пастор|біблі|збір|подяк",
    re.I)
# Наш кінцевий канал «Новини Поділля» (туди публікує сам користувач) — звідти нічого не беремо,
# ні діалог із такою назвою, ні переслане з нього.
OWN = re.compile(r"Новини\s+Поділл|novyny_podill", re.I)
TELEGRAM_SERVICE = 777000
# Робочі групи, де люди пишуть про проведені заходи (назва групи — регулярний вираз).
GROUPS = [r"ВДС\s+Поділля"]
GROUP_HOURS = (9, 19)   # двічі на день, за Києвом
GROUP_WINDOW = timedelta(hours=26)  # з запасом: GitHub інколи пропускає запуски, дублі відсіює міст
NEAR = timedelta(minutes=30)
MERGE = timedelta(minutes=3)
MAX_PHOTOS = 10
SIDE = 1600


TIE = timedelta(seconds=60)  # дві новини ближче за хвилину одна від одної — фото між ними не розділити впевнено


def when(m):
    """Час повідомлення; для пересланого — час оригіналу (так розрізняються кілька пересланих разом дописів)."""
    fw = m.forward
    return fw.date if fw is not None and getattr(fw, "date", None) else m.date


def own_photos(msgs, anchor, same):
    """Фото, що належать саме цьому тексту.

    Раніше брали всі фото автора за 30 хв, і кілька новин, надісланих підряд, отримували фото одна одної.
    Тепер: альбом із підписом — лише свій альбом; фото з підписом — своє; фото й альбоми без підпису
    дістаються найближчому за часом тексту того самого автора. Якщо два тексти майже однаково близько —
    фото віддаємо ближчому, але позначаємо новину «перевірте фото» (не змішуємо мовчки).
    Повертає (фото, сумнівно).
    """
    if anchor.grouped_id:
        return sorted((p for p in msgs if p.photo and p.grouped_id == anchor.grouped_id), key=lambda p: p.id), False
    mine = [p for p in msgs if same(p)]
    # продовження довгої замітки (Telegram розбив її на кілька повідомлень) — не окремий текст
    cont, prev = set(), None
    for a in mine:
        if prev is not None and a.text and not a.photo and prev.text and not prev.photo \
                and a.date - prev.date <= MERGE and when(a) - when(prev) <= MERGE:
            cont.add(a.id)
        prev = a
    anchors = [a for a in mine if (a.text or "").strip() and not a.action and a.id not in cont]
    owned = {a.grouped_id for a in anchors if a.grouped_id}
    units = {}
    for p in mine:
        if not p.photo or (p.text or "").strip() or (p.grouped_id and p.grouped_id in owned):
            continue
        units.setdefault(p.grouped_id or ("one", p.id), []).append(p)
    photos = [anchor] if anchor.photo else []
    doubt = False
    for unit in units.values():
        u = unit[0]
        near = sorted(
            ((abs(when(u) - when(a)), abs(u.id - a.id), a) for a in anchors
             if abs(u.date - a.date) <= NEAR and abs(when(u) - when(a)) <= NEAR),
            key=lambda x: (x[0], x[1]))
        if not near or near[0][2].id != anchor.id:
            if len(near) > 1 and near[1][2].id == anchor.id and near[1][0] - near[0][0] < TIE:
                doubt = True  # могли б бути й наші — позначаємо й цю новину
            continue
        photos += unit
        if len(near) > 1 and near[1][0] - near[0][0] < TIE:
            doubt = True
    photos.sort(key=lambda p: p.id)
    return photos, doubt


DOUBT_NOTE = "\n\n[Збирач: кілька новин цього автора надійшли майже одночасно — перевірте, чи фото саме до цієї новини]"


def looks_like_news(text, with_photo=False):
    """Схоже на новину? Довжина не важлива — дивимося на слова (остаточно вирішує хмарний редактор)."""
    if not text:
        return False
    if STRONG.search(text) or PLACES.search(text):
        return True
    hits = len(set(m.group(0).lower()[:5] for m in WORDS.finditer(text)))
    return hits >= 2 or (with_photo and hits >= 1)


def group_news(text, with_photo):
    """У групі багато розмов, тож суворіше: сильна ознака + (фото, ще одне слово чи довгий текст) або 3 слабкі."""
    if not text or len(text) < 40:
        return False
    strong = bool(STRONG.search(text) or PLACES.search(text))
    hits = len(set(m.group(0).lower()[:5] for m in WORDS.finditer(text)))
    return (strong and (with_photo or hits >= 1 or len(text) >= 200)) or hits >= 3


def person(u):
    if u is None:
        return ""
    return (" ".join(x for x in [getattr(u, "first_name", ""), getattr(u, "last_name", "")] if x)
            or getattr(u, "title", "") or "").strip()


def group_cands(client):
    """Кандидати з робочих груп: лише двічі на день (або NEWS_GROUPS_NOW=1 для перевірки)."""
    if not os.getenv("NEWS_GROUPS_NOW") and datetime.now(ZoneInfo("Europe/Kyiv")).hour not in GROUP_HOURS:
        return []
    now = datetime.now(timezone.utc)
    since, ripe = now - GROUP_WINDOW, now - timedelta(minutes=8)
    out = []
    for d in client.iter_dialogs():
        if not (d.is_group and any(re.search(g, d.name or "", re.I) for g in GROUPS)):
            continue
        if not d.date or d.date < since:
            continue
        try:
            msgs = [m for m in client.iter_messages(d.entity, limit=300) if m.date >= since - NEAR]
        except Exception as ex:
            print(f"новини: групу пропущено ({type(ex).__name__})")
            continue
        msgs.sort(key=lambda m: m.date)
        used = set()
        internal = str(d.id).replace("-100", "", 1)
        for i, m in enumerate(msgs):
            if m.out or m.id in used or m.date < since or m.date > ripe or m.action or not m.sender_id:
                continue
            text = (m.text or "").strip()
            j = i + 1
            while j < len(msgs) and msgs[j].sender_id == m.sender_id and msgs[j].text and not msgs[j].photo \
                    and msgs[j].date - msgs[j - 1].date <= MERGE and when(msgs[j]) - when(msgs[j - 1]) <= MERGE:
                text += "\n\n" + msgs[j].text.strip()
                used.add(msgs[j].id)
                j += 1
            photos, doubt = own_photos(msgs, m, lambda p, s=m.sender_id: p.sender_id == s and not p.out)
            if doubt:
                text += DOUBT_NOTE
            if not group_news(text, bool(photos)):
                continue
            used.update(p.id for p in photos)
            try:
                who = person(m.sender or client.get_entity(m.sender_id))
            except Exception:
                who = ""
            out.append({"id": f"tgg_{d.id}_{m.id}", "m": m, "text": text, "photos": photos[:MAX_PHOTOS],
                        "author": who or "учасник групи", "chat": d.name or "група",
                        "link": f"https://t.me/c/{internal}/{m.id}",
                        "authorLink": f"tg://user?id={m.sender_id}", "status": "кандидат"})
    print(f"Новини: у групах кандидатів — {len(out)}")
    return out


def post(action, payload):
    r = requests.post(os.environ["NEWS_URL"], json=dict(payload, key=os.environ["NEWS_KEY"], action=action), timeout=180)
    r.raise_for_status()
    res = r.json()
    if not res.get("ok"):
        raise RuntimeError(f"міст новин: {res.get('error')}")
    return res


def to_jpeg(data):
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((SIDE, SIDE))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue(), im


def fit(im, w, h):
    return ImageOps.fit(im, (w, h), Image.LANCZOS)


def collage(images):
    """Колаж для Viber: 1 — як є; 2 — поруч; 3 — велике + два; 4 — 2×2; 5–6 — 3×2; 7–9 — 3×3."""
    ims = images[:9]
    n = len(ims)
    if n == 0:
        return None
    W, G = 1600, 8
    if n == 1:
        canvas = ims[0]
    elif n == 2:
        cw, ch = (W - G) // 2, 1000
        canvas = Image.new("RGB", (W, ch), "white")
        for i, im in enumerate(ims):
            canvas.paste(fit(im, cw, ch), (i * (cw + G), 0))
    elif n == 3:
        H = 1100
        big_w = (W - G) * 3 // 5
        sw, sh = W - G - big_w, (H - G) // 2
        canvas = Image.new("RGB", (W, H), "white")
        canvas.paste(fit(ims[0], big_w, H), (0, 0))
        canvas.paste(fit(ims[1], sw, sh), (big_w + G, 0))
        canvas.paste(fit(ims[2], sw, sh), (big_w + G, sh + G))
    else:
        cols = 2 if n == 4 else 3
        rows = (n + cols - 1) // cols
        if n in (5, 7, 8):  # щоб не було дірок — беремо повну сітку
            rows = n // cols
            ims = ims[:rows * cols]
        cw = (W - G * (cols - 1)) // cols
        ch = cw * 3 // 4
        canvas = Image.new("RGB", (W, rows * ch + G * (rows - 1)), "white")
        for i, im in enumerate(ims):
            r, c = divmod(i, cols)
            canvas.paste(fit(im, cw, ch), (c * (cw + G), r * (ch + G)))
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def run(client, excluded):
    hours = float(os.getenv("NEWS_HOURS") or 24)
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    ripe = now - timedelta(minutes=8)  # чекаємо 8 хв, щоб фото встигли дійти
    cands = []
    for d in client.iter_dialogs():
        e = d.entity
        if not isinstance(e, User) or e.bot or e.is_self or e.deleted or d.id == TELEGRAM_SERVICE:
            continue
        if d.id in excluded or d.folder_id == 1 or not d.date or d.date < since:
            continue
        if OWN.search(d.name or ""):  # наш кінцевий канал «Новини Поділля» — звідти не беремо
            continue
        try:
            msgs = [m for m in client.iter_messages(e, limit=40) if m.date >= since - NEAR]
        except Exception as ex:
            print(f"новини: діалог пропущено ({type(ex).__name__})")
            continue
        msgs.sort(key=lambda m: m.date)
        used = set()
        for i, m in enumerate(msgs):
            if m.out or m.id in used or m.date < since or m.date > ripe or m.action:
                continue
            fw = m.forward
            if fw is not None:
                src = getattr(fw, "chat", None)
                name = (getattr(src, "title", "") or "") + " " + (getattr(src, "username", "") or "")
                if OWN.search(name + " " + (getattr(fw, "from_name", "") or "")):
                    continue
            text = (m.text or "").strip()
            # довга замітка, розбита Telegram на кілька повідомлень, — склеюємо
            j = i + 1
            while j < len(msgs) and not msgs[j].out and msgs[j].text and not msgs[j].photo \
                    and msgs[j].date - msgs[j - 1].date <= MERGE and when(msgs[j]) - when(msgs[j - 1]) <= MERGE:
                text += "\n\n" + msgs[j].text.strip()
                used.add(msgs[j].id)
                j += 1
            photos, doubt = own_photos(msgs, m, lambda p: not p.out)
            if doubt:
                text += DOUBT_NOTE
            if not looks_like_news(text, bool(photos)):
                continue
            cands.append({"id": f"tg_{d.id}_{m.id}", "m": m, "text": text, "photos": photos[:MAX_PHOTOS],
                          "author": d.name or "", "chat": "особисте",
                          "link": f"tg://openmessage?user_id={e.id}&message_id={m.id}"})

    try:
        cands += group_cands(client)
    except Exception as ex:
        print(f"новини: групи пропущено ({type(ex).__name__})")
    if not cands:
        print("Новини: кандидатів немає")
        return
    ids = [c["id"] for c in cands]
    dry = os.getenv("NEWS_DRY")  # локальна перевірка: нічого не надсилати, колажі — у папку
    known = set() if dry else set(post("newsKnown", {"ids": ids}).get("known", []))
    added = 0
    for c, nid in zip(cands, ids):
        if nid in known:
            continue
        jpgs, ims = [], []
        if Image is not None:
            for p in c["photos"]:
                try:
                    data = client.download_media(p, file=bytes)
                    j, im = to_jpeg(data)
                    jpgs.append(j)
                    ims.append(im)
                except Exception as ex:
                    print(f"новини: фото пропущено ({type(ex).__name__})")
        col = collage(ims) if len(ims) >= 2 else None
        item = {
            "id": nid,
            "time": c["m"].date.astimezone(timezone.utc).isoformat(),
            "source": "Telegram",
            "author": c["author"],
            "chat": c["chat"],
            "link": c["link"],
            "authorLink": c.get("authorLink", ""),
            "status": c.get("status", "нове"),
            "text": c["text"],
            "photos": [base64.b64encode(j).decode() for j in jpgs],
            "collage": base64.b64encode(col).decode() if col else "",
        }
        if dry:
            os.makedirs(dry, exist_ok=True)
            if col:
                open(os.path.join(dry, nid + ".jpg"), "wb").write(col)
            print(f"[перевірка] {item['author']}: фото {len(jpgs)}, {len(c['text'])} зн., «{c['text'][:70]}»")
            continue
        try:
            added += int(post("newsAdd", {"item": item}).get("added", 0))
        except Exception as ex:
            print(f"новини: не передано ({type(ex).__name__})")
    print(f"Новини: кандидатів — {len(cands)}, нових у таблиці — {added}")
