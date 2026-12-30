# -*- coding: utf-8 -*-
"""CONNECTOR — АГЕНТ: демо-стенд (лендинг + живой агент + показ всех 6 пунктов оффера).

Запуск:  python demo_server.py [--port 8811]
Слушает DEMO_HOST (по умолчанию 0.0.0.0), чтобы страницу было видно по сети и через nginx.
"""
import html
import json
import os
import re
import sys
import threading
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(BASE, "site")
LEADS = os.environ.get("DEMO_LEADS") or os.path.join(BASE, "leads.json")
USAGE = os.environ.get("DEMO_USAGE") or os.path.join(BASE, "usage.json")
PRICE = os.environ.get("DEMO_PRICE") or os.path.join(BASE, "price.json")
BOOKINGS = os.environ.get("DEMO_BOOKINGS") or os.path.join(BASE, "bookings.json")
STATS = os.environ.get("DEMO_STATS") or os.path.join(BASE, "stats.json")
VISITS = os.environ.get("DEMO_VISITS") or os.path.join(BASE, "visits.json")
CRM = os.environ.get("DEMO_CRM") or os.path.join(BASE, "crm.json")
KB = os.environ.get("DEMO_KB") or os.path.join(BASE, "kb.json")
WINBACK = os.environ.get("DEMO_WINBACK") or os.path.join(BASE, "winback.json")
VOICE = os.environ.get("DEMO_VOICE") or os.path.join(BASE, "voice.json")
LOG = os.environ.get("DEMO_LOG") or os.path.join(BASE, "server.log")
PORT = int(os.environ.get("DEMO_PORT", "8811"))
TZ = timezone(timedelta(hours=10))  # Владивосток

MAX_PER_IP_HOUR = int(os.environ.get("DEMO_MAX_IP_HOUR", "40"))    # сообщений агенту с одного адреса в час
MAX_PER_DAY_TOTAL = int(os.environ.get("DEMO_MAX_PER_DAY", "500"))  # всего обращений к LLM в сутки
MAX_REPLY_CHARS = 900
MAX_LEADS = 500
MAX_BOOKINGS = 200

_lock = threading.Lock()
_ip_hits = {}  # ip -> [timestamps]

# ---- прайс, который можно менять прямо в таблице на лендинге (пункт 6) ----
DEFAULT_PRICE = {
    "кухня": 45000,
    "шкаф": 18000,
    "столешница": 9000,
    "срок": "21–30 рабочих дней после утверждения проекта",
    "замер": "бесплатно, приезжаем в течение 1–2 дней",
    "наличие": "готовые столешницы и фурнитура — в наличии, мебель делаем под заказ",
}
PRICE_LABELS = {
    "кухня": "Кухня на заказ, ₽ за погонный метр",
    "шкаф": "Шкаф-купе, ₽ от",
    "столешница": "Столешница из кварца, ₽ за пог. метр",
    "срок": "Срок изготовления",
    "замер": "Замер",
    "наличие": "Наличие",
}
PRICE_INT_KEYS = ("кухня", "шкаф", "столешница")


def money(n):
    return "{:,}".format(int(n)).replace(",", " ") + " ₽"


def current_price():
    cur = dict(DEFAULT_PRICE)
    saved = load_json(PRICE, {})
    if isinstance(saved, dict):
        for k in DEFAULT_PRICE:
            v = saved.get(k)
            if k in PRICE_INT_KEYS:
                if isinstance(v, int) and 1000 <= v <= 10_000_000:
                    cur[k] = v
            elif isinstance(v, str) and v.strip():
                cur[k] = v.strip()[:80]
    return cur


def build_prompt(p):
    return (
        "Ты — вежливый агент мебельного салона «Демо Кухни» (демо-пример). Отвечай по-русски, "
        "кратко: 2–4 предложения, без списков и без markdown. Знаешь только это и не выдумывай иное:\n"
        f"• Кухня на заказ — от {money(p['кухня'])} за погонный метр (корпус ЛДСП, фасады МДФ).\n"
        f"• Шкаф-купе — от {money(p['шкаф'])}; столешница из кварца — от {money(p['столешница'])}/пог. м.\n"
        f"• Замер: {p['замер']}. Проект и смета — 3–5 дней после замера.\n"
        f"• Изготовление: {p['срок']}. Доставка и сборка включены.\n"
        f"• Наличие: {p['наличие']}.\n"
        "• Рассрочка 0% на 6 месяцев. Гарантия 24 месяца.\n"
        "Задача: помочь клиенту и, если он хочет замер или расчёт, попросить имя и телефон (или Telegram), "
        "затем подтвердить, что передашь менеджеру. Не называй себя языковой моделью; если выходишь за рамки "
        "прайса — скажи, что уточнишь у менеджера. Никогда не обещай скидок и не называй другие цены."
    )


FALLBACK = [
    (("цен", "стоит", "стоимость", "кухн", "шкаф", "сколько"),
     "Кухня на заказ — от __КУХНЯ__ за погонный метр, шкаф-купе — от __ШКАФ__. Замер бесплатный. "
     "Скажите размеры или оставьте телефон — передам менеджеру на расчёт."),
    (("срок", "когда", "долго", "изготов"),
     "Замер — в течение 1–2 дней, проект и смета — 3–5 дней, изготовление — __СРОК__. "
     "Хотите записаться на замер?"),
    (("наличи", "есть ли", "остат", "склад"),
     "Наличие: __НАЛИЧИЕ__. Могу записать на замер или передать менеджеру расчёт."),
    (("замер", "записа", "приехать"),
     "Отлично, замер бесплатный. Напишите, пожалуйста, имя, телефон и удобный день — передам менеджеру."),
    (("рассроч", "кредит", "оплат"),
     "Есть рассрочка 0% на 6 месяцев. Оплата после утверждения проекта."),
]

TOPICS = [
    ("цена", ("цен", "стоит", "стоимость", "сколько", "прайс", "смет")),
    ("сроки", ("срок", "когда", "долго", "изготов")),
    ("наличие", ("наличи", "есть ли", "остат", "склад")),
    ("замер", ("замер", "записа", "приехать")),
    ("оплата", ("рассроч", "кредит", "оплат", "гарант")),
]

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря"]
SLOT_TIMES = ("10:00", "12:00", "15:00", "18:00")


def now_str():
    return datetime.now(TZ).strftime("%d.%m.%Y %H:%M")


def today_key():
    return datetime.now(TZ).strftime("%Y-%m-%d")


def read_key():
    k = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if k:
        return k
    for envp in (os.path.join(BASE, ".env"),
                 r"C:\Users\druzh\AppData\Local\hermes\.env"):
        try:
            txt = open(envp, encoding="utf-8", errors="replace").read()
            m = re.search(r"^DEEPSEEK_API_KEY=(.+)$", txt, re.M)
            if m:
                return m.group(1).strip().strip('"').strip("'")
        except OSError:
            pass
    return ""


API_KEY = read_key()


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def usage_today():
    u = load_json(USAGE, {})
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    if u.get("день") != day:
        u = {"день": day, "запросов": 0}
    return u


def ip_allowed(ip):
    now = time.time()
    with _lock:
        hits = [t for t in _ip_hits.get(ip, []) if now - t < 3600]
        if len(hits) >= MAX_PER_IP_HOUR:
            _ip_hits[ip] = hits
            return False
        hits.append(now)
        _ip_hits[ip] = hits
        return True


# ---------------- статистика для сводки (пункт 4) ----------------
def stats_today():
    s = load_json(STATS, {})
    if s.get("день") != today_key():
        s = {"день": today_key(), "диалогов": 0, "вопросов": 0, "темы": {}, "заявок": 0, "записей": 0}
    s.setdefault("темы", {})
    return s


def stats_bump(field, topic=None):
    s = stats_today()
    s[field] = int(s.get(field, 0)) + 1
    if topic:
        s["темы"][topic] = int(s["темы"].get(topic, 0)) + 1
    with _lock:
        save_json(STATS, s)


def topic_of(text):
    low = text.lower()
    for name, keys in TOPICS:
        if any(k in low for k in keys):
            return name
    return "другое"


# ---------------- агент ----------------
def fallback_reply(text):
    p = current_price()
    low = text.lower()
    for keys, ans in FALLBACK:
        if any(k in low for k in keys):
            return (ans.replace("__КУХНЯ__", money(p["кухня"]))
                       .replace("__ШКАФ__", money(p["шкаф"]))
                       .replace("__СРОК__", p["срок"])
                       .replace("__НАЛИЧИЕ__", p["наличие"][:1].lower() + p["наличие"][1:]))
    return ("Я подскажу по ценам, срокам, наличию и записи на замер. Напишите, что вас интересует, "
            "или оставьте имя и телефон — передам менеджеру.")


def llm_reply(messages):
    """Возвращает (текст, использован_ли_llm)."""
    last = messages[-1]["content"] if messages else ""
    if not API_KEY:
        return fallback_reply(last), False
    u = usage_today()
    if u["запросов"] >= MAX_PER_DAY_TOTAL:
        return fallback_reply(last), False
    sys_prompt = build_prompt(current_price())
    hit = kb_find(last)
    if hit:
        sys_prompt += ("\n\nДополнительно загружен документ «" + hit[0] + "». Если вопрос клиента о нём — "
                       "отвечай по этому тексту, не выдумывая: " + hit[1][:1200])
    payload = {
        "model": "deepseek-chat",
        "messages": [{"role": "system", "content": sys_prompt}] + messages[-12:],
        "max_tokens": 260,
        "temperature": 0.3,
    }
    req = urllib.request.Request(
        "https://api.deepseek.com/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + API_KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        reply = data["choices"][0]["message"]["content"].strip()
        u["запросов"] += 1
        with _lock:
            save_json(USAGE, u)
        return reply[:MAX_REPLY_CHARS], True
    except urllib.error.HTTPError as e:
        log(f"LLM HTTP {e.code}: {e.read()[:300]!r}")
    except Exception as e:  # noqa: BLE001
        log(f"LLM error: {e!r}")
    return fallback_reply(last), False



def read_env(name):
    """Значение из окружения или из /opt/demo-agency/.env (без печати секретов)."""
    v = os.environ.get(name, "").strip()
    if v:
        return v
    try:
        for line in open(os.path.join(BASE, ".env"), encoding="utf-8", errors="replace"):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _push(url, headers, payload, tag):
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        with urllib.request.urlopen(req, timeout=8) as r:
            log("уведомление {}: ok {}".format(tag, getattr(r, "status", 200)))
    except Exception as e:  # noqa: BLE001
        log("уведомление {}: ошибка {}".format(tag, repr(e)[:200]))


def notify_owner(text):
    """Заявка владельцу в Telegram и MAX. Нет ключей — молча ничего не делает."""
    if read_env("DEMO_NO_NOTIFY"):
        return
    tg, chat = read_env("TG_BOT_TOKEN"), read_env("TG_CHAT_ID")
    mx, user = read_env("MAX_BOT_TOKEN"), read_env("MAX_USER_ID")
    if tg and chat:
        threading.Thread(target=_push, args=(
            "https://api.telegram.org/bot{}/sendMessage".format(tg),
            {"Content-Type": "application/json"},
            {"chat_id": chat, "text": text, "disable_web_page_preview": True}, "telegram"),
            daemon=True).start()
    if mx and user:
        threading.Thread(target=_push, args=(
            "https://platform-api2.max.ru/messages?user_id={}".format(user),
            {"Authorization": mx, "Content-Type": "application/json"},
            {"text": text}, "max"), daemon=True).start()


def visit_bump():
    """Счётчик посещений лендинга: по дням и всего. Без cookie и внешних сервисов."""
    v = load_json(VISITS, {})
    d = today_key()
    дни = v.get("по_дням", {})
    дни[d] = int(дни.get(d, 0)) + 1
    v["по_дням"] = dict(sorted(дни.items())[-60:])
    v["всего"] = int(v.get("всего", 0)) + 1
    with _lock:
        save_json(VISITS, v)


def add_lead(name, contact, text):
    leads = load_json(LEADS, [])
    nid = max([int(x.get("id", 0)) for x in leads] or [0]) + 1
    rec = {"id": nid, "время": now_str(), "имя": name, "контакт": contact, "запрос": text, "источник": "лендинг"}
    leads.append(rec)
    leads = leads[-MAX_LEADS:]
    with _lock:
        save_json(LEADS, leads)
    notify_owner("Новая заявка с сайта\n" + lead_card(rec)
                 + "\nВсе заявки: https://109.107.181.173.nip.io/demo/zayavki")
    return rec


def lead_card(rec):
    return ("Заявка №{}\nВремя: {}\nИмя: {}\nКонтакт: {}\nЗапрос: {}\nИсточник: {}"
            .format(rec.get("id"), rec.get("время"), rec.get("имя"), rec.get("контакт"),
                    rec.get("запрос") or "—", rec.get("источник") or "лендинг"))


def leads_page():
    leads = load_json(LEADS, [])
    rows = []
    for x in reversed(leads):
        rows.append(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                x.get("id", ""), html.escape(str(x.get("время", ""))), html.escape(str(x.get("имя", ""))),
                html.escape(str(x.get("контакт", ""))), html.escape(str(x.get("запрос", "")))))
    body = "\n".join(rows) or '<tr><td colspan="5" style="color:#777">Заявок пока нет</td></tr>'
    page = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Таблица заявок — CONNECTOR — АГЕНТ</title>
<style>body{font:15px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;background:#f4f6f9;color:#16202b;margin:0}
.w{max-width:1000px;margin:0 auto;padding:24px 16px}
h1{font-size:24px;margin:0 0 6px}p.n{color:#5b6b7c;margin:0 0 16px}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #dde3ea;border-radius:10px;overflow:hidden}
th,td{padding:10px 12px;border-bottom:1px solid #eef2f6;text-align:left;vertical-align:top}
th{background:#eaf1f9;color:#1a4f8b;font-size:13px;text-transform:uppercase;letter-spacing:.3px}
a{color:#1a4f8b}</style></head><body><div class="w">
<h1>Таблица заявок</h1>
<p class="n">Всего заявок: __N__ · обновлено __T__ · посещений лендинга: сегодня __VD__ · всего __VT__ · <a href=".">на лендинг</a> · <a href="zayavki">обновить</a></p>
<table><tr><th>№</th><th>Время</th><th>Имя</th><th>Контакт</th><th>Запрос</th></tr>
__BODY__
</table></div></body></html>"""
    v = load_json(VISITS, {})
    return (page.replace("__N__", str(len(leads))).replace("__T__", now_str()).replace("__BODY__", body)
            .replace("__VD__", str(int(v.get("по_дням", {}).get(today_key(), 0)))).replace("__VT__", str(int(v.get("всего", 0)))))


# ---------------- запись на замер (пункт 2) ----------------
def slots_list():
    bookings = load_json(BOOKINGS, [])
    taken = {b.get("код") for b in bookings if b.get("статус") != "отменена"}
    out = []
    today = datetime.now(TZ).date()
    for d in range(1, 4):
        day = today + timedelta(days=d)
        for t in SLOT_TIMES:
            code = f"{day.strftime('%Y-%m-%d')} {t}"
            label = f"{day.day} {MONTHS[day.month - 1]}, {t}"
            out.append({"код": code, "подпись": label, "занято": code in taken})
    return out


def add_booking(slot, name, phone, address):
    bookings = load_json(BOOKINGS, [])
    nid = max([int(x.get("id", 0)) for x in bookings] or [0]) + 1
    label = next((s["подпись"] for s in slots_list() if s["код"] == slot), slot)
    rec = {"id": nid, "время": now_str(), "код": slot, "подпись": label,
           "имя": name, "телефон": phone, "адрес": address, "статус": "подтверждена"}
    bookings.append(rec)
    bookings = bookings[-MAX_BOOKINGS:]
    with _lock:
        save_json(BOOKINGS, bookings)
    notify_owner("Запись на замер №{}\n{} · {}\nИмя: {}\nТелефон: {}\nАдрес: {}\nВремя: {}".format(
        nid, rec["подпись"], rec["код"], name, phone, address or "—", rec["время"]))
    return rec


def booking_confirm(rec):
    return ("Здравствуйте, {}! Вы записаны на бесплатный замер: {}.\n"
            "Адрес: {}\n"
            "Мастер приедет в это время, за день до визита пришлём напоминание. "
            "Если планы изменились — просто ответьте на это сообщение."
            .format(rec["имя"], rec["подпись"], rec["адрес"] or "уточним по телефону"))


# ---------------- сводка за день (пункт 4) ----------------
def digest():
    s = stats_today()
    leads = load_json(LEADS, [])
    bookings = load_json(BOOKINGS, [])
    today = datetime.now(TZ).strftime("%d.%m.%Y")
    lines = [f"Сводка за {today}", ""]
    lines.append(f"Диалогов: {s.get('диалогов', 0)} · вопросов: {s.get('вопросов', 0)}")
    topics = sorted(s.get("темы", {}).items(), key=lambda kv: -kv[1])[:4]
    if topics:
        lines.append("Чаще спрашивали: " + ", ".join(f"{k} — {v}" for k, v in topics))
    lines.append(f"Заявок: {s.get('заявок', 0)} · записей на замер: {s.get('записей', 0)}")
    if leads:
        last = leads[-1]
        lines.append(f"Последняя заявка: {last.get('имя', '')} — «{(last.get('запрос') or 'без текста')[:80]}»")
    if bookings:
        b = bookings[-1]
        lines.append(f"Ближайшая запись: {b.get('подпись', '')} — {b.get('имя', '')}, {b.get('телефон', '')}")
    text = "\n".join(lines)
    if bookings:
        b = bookings[-1]
        reminder = (f"Здравствуйте, {b.get('имя', 'клиент')}! Напоминаю: {b.get('подпись', '')} — "
                    f"бесплатный замер по адресу {b.get('адрес') or 'уточним по телефону'}. "
                    "Мастер позвонит заранее. Если время не подходит — напишите, перенесём.")
    else:
        reminder = ("Пока записей на замер нет. Оформите запись в пункте 2 — "
                    "и здесь появится текст напоминания, который агент отправит клиенту накануне.")
    return {"text": text, "напоминание": reminder,
            "данные": {"диалогов": s.get("диалогов", 0), "вопросов": s.get("вопросов", 0),
                       "тем": s.get("темы", {}), "заявок": s.get("заявок", 0),
                       "записей": s.get("записей", 0)}}


# ================ пункт 7: заявка сразу в CRM (amoCRM / Битрикс24) ================
CRM_STAGES = ("Новая заявка", "Замер", "Заказ")
CRM_MANAGER = "Ирина, менеджер"
MAX_DEALS = 100


def crm_list():
    d = load_json(CRM, [])
    return d if isinstance(d, list) else []


def crm_hook(rec):
    """Полезная нагрузка, которую агент отправит в amoCRM API v4 (демо-пример)."""
    return {
        "запрос": "POST https://<ваш-портал>.amocrm.ru/api/v4/leads",
        "заголовок": "Authorization: Bearer <долгосрочный токен интеграции>",
        "тело": {
            "name": rec["название"],
            "pipeline_id": 1,
            "status_id": 1,
            "responsible_user_id": "Ирина",
            "_embedded": {"tags": [{"name": "CONNECTOR"}, {"name": "сайт"}]},
            "custom_fields_values": [
                {"field_code": "PHONE", "values": [{"value": rec["контакт"]}]},
                {"field_name": "Источник", "values": [{"value": rec["источник"]}]},
                {"field_name": "Что нужно", "values": [{"value": rec["потребность"] or "—"}]},
            ],
        },
        "для_Битрикс24": "crm.lead.add (REST): TITLE, NAME, PHONE, SOURCE_ID=CALL/SITE, COMMENTS",
    }


def crm_card(rec):
    s = money(rec["сумма"]) if rec.get("сумма") else "уточняется у клиента"
    return ("Сделка №{} · {}\nВоронка: Продажи · мебель\nКлиент: {}\nКонтакт: {}\n"
            "Что нужно: {}\nСумма: {}\nОтветственный: {}\nЗадача: {}\nИсточник: {}\nСоздана: {}"
            .format(rec["id"], rec["этап"], rec["имя"], rec["контакт"], rec["потребность"] or "—",
                    s, rec["ответственный"], rec["задача"], rec["источник"], rec["время"]))


def crm_board(deals):
    board = {s: [] for s in CRM_STAGES}
    for d in deals:
        board.setdefault(d.get("этап", CRM_STAGES[0]), []).append(d)
    return board


def add_crm_deal(name, contact, need, amount):
    deals = crm_list()
    nid = max([int(x.get("id", 0)) for x in deals] or [1040]) + 1
    title = (need[:48].strip() or "Заявка с сайта") + " — " + name
    rec = {"id": nid, "время": now_str(), "название": title[:120], "имя": name, "контакт": contact,
           "потребность": need, "этап": CRM_STAGES[0], "ответственный": CRM_MANAGER,
           "сумма": amount, "источник": "CONNECTOR — АГЕНТ · сайт",
           "задача": "Перезвонить в течение 15 минут"}
    deals.append(rec)
    with _lock:
        save_json(CRM, deals[-MAX_DEALS:])
    notify_owner("Сделка №{} из формы на сайте\n{}\nКонтакт: {}\nСумма: {}\nВремя: {}".format(
        rec["id"], rec["название"], contact or "—", money(amount) if amount else "—", rec["время"]))
    return rec


# ================ пункт 8: база знаний из документов и сайта ================
KB_MAX_DOCS = 5
KB_MAX_CHARS = 6000
_KB_STOP = {"какой", "какая", "какие", "сколько", "можно", "нужно", "почему", "когда", "есть", "вас",
            "ваш", "ваша", "ваши", "это", "что", "как", "для", "или", "при", "про", "мне", "нам", "они",
            "она", "его", "все", "где", "ли", "вы", "мы", "не", "на", "по", "от", "до", "за", "из"}


def kb_list():
    d = load_json(KB, [])
    return d if isinstance(d, list) else []


def kb_chunks(text):
    """Режем документ на смысловые куски ~180 знаков: по абзацам, длинные абзацы — по строкам."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    out = []
    for b in blocks:
        lines = [x.strip() for x in b.split("\n") if x.strip()]
        cur = ""
        for ln in lines:
            if cur and len(cur) + len(ln) + 1 > 180:
                out.append(cur)
                cur = ln
            else:
                cur = (cur + " " + ln).strip()
        if cur:
            out.append(cur)
    return out[:80]


def kb_tokens(s):
    return re.findall(r"[а-яёa-z0-9]+", s.lower())


def kb_stems(s):
    return {w[:5] for w in kb_tokens(s) if len(w) >= 5 and w not in _KB_STOP}


def kb_find(question):
    """Ищет самый подходящий фрагмент в загруженных документах. Возвращает (название, фрагмент, счёт) или None."""
    qs = kb_stems(question)
    qt = kb_tokens(question)
    if not qs:
        return None
    best = None
    for doc in kb_list():
        for ch in kb_chunks(doc.get("текст", "")):
            low = ch.lower()
            score = len(qs & kb_stems(ch))
            for i in range(len(qt) - 1):
                a, b = qt[i], qt[i + 1]
                if len(a) >= 2 and len(b) >= 2 and re.search(re.escape(a[:5]) + r"\W+" + re.escape(b[:5]), low):
                    score += 1.5
            if score > 0 and (best is None or score > best[2]):
                best = (doc.get("название") or "Документ", ch, score)
    return best


def kb_add(title, text):
    docs = kb_list()
    if len(docs) >= KB_MAX_DOCS:
        return None, f"в демо можно загрузить до {KB_MAX_DOCS} документов — очистите базу и загрузите снова"
    nid = max([int(x.get("id", 0)) for x in docs] or [0]) + 1
    text = text[:KB_MAX_CHARS]
    rec = {"id": nid, "название": (title or "Документ")[:80], "текст": text, "добавлен": now_str(),
           "знаков": len(text), "фрагментов": len(kb_chunks(text))}
    docs.append(rec)
    with _lock:
        save_json(KB, docs)
    return rec, None


def kb_docs_view():
    return [{"id": d["id"], "название": d["название"], "знаков": d.get("знаков", len(d.get("текст", ""))),
             "фрагментов": d.get("фрагментов", len(kb_chunks(d.get("текст", "")))),
             "добавлен": d.get("добавлен", "")} for d in kb_list()]


def kb_ask(question):
    hit = kb_find(question)
    if not hit:
        return {"ответ": "В загруженных документах этого нет. Передам вопрос менеджеру — он ответит точно.",
                "источник": None, "фрагмент": "", "совпадений": 0, "llm": False}
    title, chunk, score = hit
    if API_KEY and usage_today()["запросов"] < MAX_PER_DAY_TOTAL:
        sys_prompt = ("Ты — агент компании. Ответь на вопрос клиента ТОЛЬКО по тексту документа «" + title +
                      "». Если в тексте ответа нет — скажи, что уточнишь у менеджера. 1–3 предложения, "
                      "без markdown, не выдумывай факты.\n\nТекст документа:\n" + chunk)
        payload = {"model": "deepseek-chat",
                   "messages": [{"role": "system", "content": sys_prompt},
                                {"role": "user", "content": question}],
                   "max_tokens": 180, "temperature": 0.2}
        req = urllib.request.Request("https://api.deepseek.com/chat/completions",
                                     data=json.dumps(payload).encode("utf-8"),
                                     headers={"Authorization": "Bearer " + API_KEY,
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            reply = data["choices"][0]["message"]["content"].strip()[:600]
            u = usage_today()
            u["запросов"] += 1
            with _lock:
                save_json(USAGE, u)
            return {"ответ": reply, "источник": title, "фрагмент": chunk, "совпадений": score, "llm": True}
        except Exception as e:  # noqa: BLE001
            log(f"KB LLM error: {e!r}")
    return {"ответ": f"По документу «{title}»: {chunk}", "источник": title, "фрагмент": chunk,
            "совпадений": score, "llm": False}


# ================ пункт 9: возврат старых клиентов ================
WINBACK_CLIENTS = [
    {"имя": "Ольга", "телефон": "+7 914 555-24-18", "покупала": "кухня «Милан», 3,2 м", "дней_назад": 218},
    {"имя": "Сергей", "телефон": "+7 924 111-70-05", "покупала": "шкаф-купе 2,4 м", "дней_назад": 301},
    {"имя": "Марина", "телефон": "+7 908 442-19-63", "покупала": "столешница из кварца, 2,6 м", "дней_назад": 164},
    {"имя": "Дмитрий", "телефон": "+7 914 700-33-11", "покупала": "кухня «Лофт», 2,8 м", "дней_назад": 389},
    {"имя": "Елена", "телефон": "+7 902 055-61-42", "покупала": "шкаф-купе и столешница", "дней_назад": 122},
]


def winback_clients():
    today = datetime.now(TZ).date()
    out = []
    for i, c in enumerate(WINBACK_CLIENTS, 1):
        d = today - timedelta(days=c["дней_назад"])
        out.append({"id": i, "имя": c["имя"], "телефон": c["телефон"], "покупала": c["покупала"],
                    "дата": d.strftime("%d.%m.%Y"), "дней_назад": c["дней_назад"]})
    return out


def winback_text(c, p):
    if c["дней_назад"] >= 300:
        head = ("Здравствуйте, {}! Это «Демо Кухни». Ваш заказ — {}, это было {}. "
                "Прошло уже больше года.".format(c["имя"], c["покупала"], c["дата"]))
    else:
        head = ("Здравствуйте, {}! Это «Демо Кухни». Ваш заказ — {}, это было {}, {} дн. назад."
                .format(c["имя"], c["покупала"], c["дата"], c["дней_назад"]))
    mid = (" Сейчас кухня на заказ — от {} за погонный метр, шкаф-купе — от {}. "
           .format(money(p["кухня"]), money(p["шкаф"])))
    tail = ("Если планируете обновление или вторую комнату — замер бесплатный, цена держится 14 дней "
            "после замера. Ответьте «да» — подберём удобное время. Если тема не актуальна, напишите "
            "«нет» — больше не потревожим.")
    return head + mid + tail


def winback_run():
    p = current_price()
    msgs = []
    for c in winback_clients():
        msgs.append({"клиент": c["имя"], "телефон": c["телефон"], "текст": winback_text(c, p),
                     "статус": "готово к отправке"})
    camp = {"id": 1, "время": now_str(), "канал": "MAX (демо)", "клиентов": len(msgs),
            "сообщения": msgs,
            "итог": ("Сформировано {} персональных сообщений под текущий прайс. В демо они никому не "
                     "отправляются — это образец рассылки, которую агент отправит из вашего MAX или "
                     "Telegram.").format(len(msgs))}
    with _lock:
        save_json(WINBACK, camp)
    return camp


# ================ пункт 10: голосовой модуль ================
VOICE_RATES = [
    {"кто": "Шаблонный обзвон роботом", "цена": "от 0,21 ₽/мин", "что": "скрипт без ИИ, кнопки"},
    {"кто": "Готовый сервис (обзор)", "цена": "1,5–3 ₽/мин", "что": "типовой голосовой робот"},
    {"кто": "Tomoru", "цена": "от 6 ₽/мин", "что": "без абонентской платы"},
    {"кто": "Мелион", "цена": "5 / 8 / 14,5 ₽", "что": "за состоявшийся разговор"},
    {"кто": "AI-бот (обзор рынка)", "цена": "до 14 ₽/мин", "что": "сложный диалог"},
]
VOICE_RATE = 6.0  # ставка для расчёта в демо: 6 ₽/мин (Tomoru, от 6 ₽/мин)


def voice_call(phone, question):
    p = current_price()
    a1 = fallback_reply(question)
    script = [
        {"роль": "клиент", "текст": question},
        {"роль": "агент", "текст": a1},
        {"роль": "клиент", "текст": "Да, давайте завтра в 12:00, адрес Светланская 15."},
        {"роль": "агент", "текст": "Записал: бесплатный замер завтра в 12:00, Светланская 15. "
                                    "За день до визита пришлю напоминание. Хорошего дня!"},
    ]
    chars = sum(len(x["текст"]) for x in script)
    sec = max(35, min(150, round(chars / 9)))
    cost = round(sec / 60.0 * VOICE_RATE, 2)
    dur = "{}:{:02d}".format(sec // 60, sec % 60)
    formula = "{} с = {} мин × {} ₽/мин = {} ₽".format(
        sec, ("{:.2f}".format(sec / 60.0)).replace(".", ","),
        ("{:.0f}".format(VOICE_RATE)), ("{:.2f}".format(cost)).replace(".", ","))
    rec = {"время": now_str(), "телефон": phone, "вопрос": question[:200], "транскрипт": script,
           "секунд": sec, "длительность": dur, "ставка": VOICE_RATE, "стоимость": cost,
           "формула": formula,
           "итог": "Агент принял звонок и записал на замер (учебный звонок: в расписание стенда не попадает)."}
    calls = load_json(VOICE, [])
    if not isinstance(calls, list):
        calls = []
    calls.append(rec)
    with _lock:
        save_json(VOICE, calls[-50:])
    return rec


class Handler(BaseHTTPRequestHandler):
    server_version = "connector-agent/2.0"

    def log_message(self, fmt, *args):  # тише в консоль
        log("HTTP " + (fmt % args))

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:  # noqa: BLE001
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if n <= 0 or n > 20000:
            return None
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            ua = (self.headers.get("User-Agent") or "").lower()
            if not any(b in ua for b in ("bot", "curl", "python", "wget", "health", "uptime")):
                try:
                    visit_bump()
                except Exception as e:  # noqa: BLE001
                    log("счётчик посещений: " + repr(e)[:120])
            try:
                return self._send(200, open(os.path.join(SITE, "index.html"), encoding="utf-8").read())
            except OSError as e:
                return self._send(500, "index.html не найден: " + str(e), "text/plain; charset=utf-8")
        # Картинки из site/ (логотип и пр.): раньше статика не отдавалась и
        # logo.png в шапке давал 404. Только известные расширения и только
        # имя файла без пути — выйти за пределы site/ нельзя.
        if path.lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".ico", ".webp")):
            имя = os.path.basename(path)
            файл = os.path.join(SITE, имя)
            if os.path.isfile(файл):
                типы = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                        "svg": "image/svg+xml", "ico": "image/x-icon", "webp": "image/webp"}
                тип = типы.get(имя.lower().rsplit(".", 1)[-1])
                if тип:
                    with open(файл, "rb") as ф:
                        return self._send(200, ф.read(), тип)
        if path.lower().endswith(".html"):
            имя = os.path.basename(path)
            файл = os.path.join(SITE, имя)
            if os.path.isfile(файл):
                with open(файл, encoding="utf-8") as ф:
                    return self._send(200, ф.read())
        if path in ("/zayavki", "/zayavki/"):
            return self._send(200, leads_page())
        if path == "/api/leads":
            return self._json(200, {"leads": load_json(LEADS, [])})
        if path == "/api/visits":
            v = load_json(VISITS, {})
            d = today_key()
            return self._json(200, {"сегодня": int(v.get("по_дням", {}).get(d, 0)), "всего": int(v.get("всего", 0)),
                                    "по_дням": v.get("по_дням", {})})
        if path == "/api/health":
            u = usage_today()
            return self._json(200, {"ok": True, "llm": bool(API_KEY), "запросов_за_день": u["запросов"],
                                    "лимит_в_день": MAX_PER_DAY_TOTAL, "время": now_str()})
        if path == "/api/price":
            return self._json(200, {"price": current_price(), "default": DEFAULT_PRICE,
                                    "labels": PRICE_LABELS, "целые": list(PRICE_INT_KEYS)})
        if path == "/api/slots":
            return self._json(200, {"slots": slots_list()})
        if path == "/api/bookings":
            return self._json(200, {"bookings": load_json(BOOKINGS, [])})
        if path == "/api/digest":
            return self._json(200, digest())
        if path in ("/otchet", "/otchet/"):
            try:
                return self._send(200, open(os.path.join(SITE, "otchet.html"), encoding="utf-8").read())
            except OSError as e:
                return self._send(500, "otchet.html не найден: " + str(e), "text/plain; charset=utf-8")
        if path == "/api/crm":
            deals = crm_list()
            return self._json(200, {"этапы": list(CRM_STAGES), "сделки": deals,
                                    "воронка": crm_board(deals), "менеджер": CRM_MANAGER})
        if path == "/api/kb":
            docs = kb_docs_view()
            return self._json(200, {"документы": docs, "всего": len(docs),
                                    "лимит_документов": KB_MAX_DOCS, "лимит_знаков": KB_MAX_CHARS})
        if path == "/api/winback":
            return self._json(200, {"клиенты": winback_clients(),
                                    "кампания": load_json(WINBACK, None)})
        if path == "/api/voice/rates":
            return self._json(200, {"ставки": VOICE_RATES, "коридор": "0,21–14 ₽/мин",
                                    "ставка_демо": VOICE_RATE})
        return self._send(404, "Не найдено", "text/plain; charset=utf-8")

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        data = self._read_json()
        if data is None:
            return self._json(400, {"error": "нужен JSON"})
        ip = self.client_address[0]
        if path == "/api/chat":
            msgs = data.get("messages")
            if not isinstance(msgs, list) or not msgs:
                return self._json(400, {"error": "пустой список сообщений"})
            clean = []
            for m in msgs[-12:]:
                if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
                    c = str(m.get("content", ""))[:1500].strip()
                    if c:
                        clean.append({"role": m["role"], "content": c})
            if not clean or clean[-1]["role"] != "user":
                return self._json(400, {"error": "последнее сообщение должно быть от пользователя"})
            if not ip_allowed(ip):
                return self._json(429, {"error": "слишком много сообщений, попробуйте позже",
                                        "reply": "Давайте сделаем паузу: я вернусь через час. А пока оставьте заявку — менеджер свяжется."})
            user_text = clean[-1]["content"]
            is_new_dialog = len([m for m in clean if m["role"] == "user"]) == 1
            stats_bump("вопросов", topic_of(user_text))
            if is_new_dialog:
                stats_bump("диалогов")
            reply, used = llm_reply(clean)
            log(f"chat ip={ip} llm={used} in={len(clean)} out={len(reply)}")
            return self._json(200, {"reply": reply, "llm": used})
        if path == "/api/lead":
            name = str(data.get("name", "")).strip()[:80]
            contact = str(data.get("contact", "")).strip()[:80]
            text = str(data.get("text", "")).strip()[:600]
            if not name or not contact:
                return self._json(400, {"error": "нужны имя и контакт"})
            rec = add_lead(name, contact, text)
            stats_bump("заявок")
            log(f"lead #{rec['id']} from ip={ip}")
            return self._json(200, {"ok": True, "id": rec["id"], "карточка": lead_card(rec)})
        if path == "/api/booking":
            if data.get("reset"):
                with _lock:
                    save_json(BOOKINGS, [])
                return self._json(200, {"ok": True, "slots": slots_list()})
            slot = str(data.get("slot", "")).strip()[:30]
            name = str(data.get("name", "")).strip()[:80]
            phone = str(data.get("phone", "")).strip()[:60]
            address = str(data.get("address", "")).strip()[:200]
            avail = {s["код"]: s for s in slots_list()}
            if slot not in avail:
                return self._json(400, {"error": "выберите время из списка"})
            if avail[slot]["занято"]:
                return self._json(409, {"error": "это время уже занято, выберите другое", "slots": slots_list()})
            if not name or len(re.sub(r"\D", "", phone)) < 5:
                return self._json(400, {"error": "нужны имя и телефон"})
            rec = add_booking(slot, name, phone, address)
            stats_bump("записей")
            log(f"booking #{rec['id']} {rec['код']} from ip={ip}")
            return self._json(200, {"ok": True, "id": rec["id"], "подпись": rec["подпись"],
                                    "подтверждение": booking_confirm(rec), "slots": slots_list()})
        if path == "/api/price":
            if data.get("reset"):
                with _lock:
                    try:
                        os.remove(PRICE)
                    except OSError:
                        pass
                return self._json(200, {"ok": True, "price": current_price()})
            incoming = data.get("price")
            if not isinstance(incoming, dict):
                return self._json(400, {"error": "нужен объект price"})
            cur = current_price()
            changed = []
            for k in DEFAULT_PRICE:
                if k not in incoming:
                    continue
                v = incoming[k]
                if k in PRICE_INT_KEYS:
                    digits = re.sub(r"[^\d]", "", str(v))
                    if not digits or not (1000 <= int(digits) <= 10_000_000):
                        return self._json(400, {"error": f"«{PRICE_LABELS[k]}»: нужно число от 1 000 до 10 000 000"})
                    if int(digits) != cur[k]:
                        cur[k] = int(digits)
                        changed.append(PRICE_LABELS[k])
                else:
                    sv = str(v).strip()[:80]
                    if not sv:
                        return self._json(400, {"error": f"«{PRICE_LABELS[k]}»: пустое значение"})
                    if sv != cur[k]:
                        cur[k] = sv
                        changed.append(PRICE_LABELS[k])
            with _lock:
                save_json(PRICE, cur)
            log(f"price changed: {changed} from ip={ip}")
            return self._json(200, {"ok": True, "price": cur, "изменено": changed})
        if path == "/api/crm":
            if data.get("reset"):
                with _lock:
                    save_json(CRM, [])
                return self._json(200, {"ok": True, "сделки": [], "воронка": crm_board([]),
                                        "этапы": list(CRM_STAGES)})
            if "id" in data and "этап" in data:
                stage = str(data.get("этап", "")).strip()
                if stage not in CRM_STAGES:
                    return self._json(400, {"error": "неизвестный этап"})
                try:
                    did = int(data.get("id"))
                except (TypeError, ValueError):
                    return self._json(400, {"error": "нужен номер сделки"})
                deals = crm_list()
                hit = None
                for d in deals:
                    if int(d.get("id", 0)) == did:
                        d["этап"] = stage
                        hit = d
                if hit is None:
                    return self._json(404, {"error": "сделка не найдена"})
                with _lock:
                    save_json(CRM, deals)
                return self._json(200, {"ok": True, "id": did, "этап": stage, "карточка": crm_card(hit),
                                        "воронка": crm_board(deals), "этапы": list(CRM_STAGES)})
            name = str(data.get("name", "")).strip()[:80]
            contact = str(data.get("contact", "")).strip()[:80]
            need = str(data.get("need", "")).strip()[:200]
            raw_sum = re.sub(r"[^\d]", "", str(data.get("сумма", "")))
            amount = int(raw_sum) if raw_sum and 0 < int(raw_sum) <= 10_000_000 else None
            if not name or not contact:
                return self._json(400, {"error": "нужны имя и контакт"})
            rec = add_crm_deal(name, contact, need, amount)
            deals = crm_list()
            log(f"crm deal #{rec['id']} from ip={ip}")
            return self._json(200, {"ok": True, "id": rec["id"], "сделка": rec, "карточка": crm_card(rec),
                                    "вебхук": crm_hook(rec), "воронка": crm_board(deals),
                                    "этапы": list(CRM_STAGES)})
        if path == "/api/kb":
            if data.get("reset"):
                with _lock:
                    save_json(KB, [])
                return self._json(200, {"ok": True, "документы": [], "всего": 0})
            title = str(data.get("название", "")).strip()[:80]
            text = str(data.get("текст", "")).strip()
            if len(text) < 40:
                return self._json(400, {"error": "текст документа слишком короткий — нужно не меньше 40 знаков"})
            rec, err = kb_add(title, text)
            if err:
                return self._json(400, {"error": err})
            log(f"kb doc #{rec['id']} chars={rec['знаков']} from ip={ip}")
            docs = kb_docs_view()
            return self._json(200, {"ok": True, "документ": {"id": rec["id"], "название": rec["название"],
                                                             "знаков": rec["знаков"], "фрагментов": rec["фрагментов"]},
                                    "документы": docs, "всего": len(docs)})
        if path == "/api/kb/ask":
            q = str(data.get("вопрос", "")).strip()[:300]
            if not q:
                return self._json(400, {"error": "нужен вопрос"})
            res = kb_ask(q)
            log(f"kb ask llm={res['llm']} score={res['совпадений']} from ip={ip}")
            return self._json(200, res)
        if path == "/api/winback":
            if data.get("reset"):
                with _lock:
                    try:
                        os.remove(WINBACK)
                    except OSError:
                        pass
                return self._json(200, {"ok": True, "кампания": None, "клиенты": winback_clients()})
            if data.get("запустить"):
                camp = winback_run()
                log(f"winback campaign started from ip={ip}")
                return self._json(200, {"ok": True, "кампания": camp})
            return self._json(400, {"error": "передайте {\"запустить\": true} или {\"reset\": true}"})
        if path == "/api/voice/call":
            phone = str(data.get("phone", "")).strip()[:40]
            q = str(data.get("вопрос") or data.get("question") or "").strip()[:200]
            if not q:
                return self._json(400, {"error": "нужен вопрос клиента"})
            rec = voice_call(phone or "+7 000 000-00-00", q)
            log(f"voice call sec={rec['секунд']} cost={rec['стоимость']} from ip={ip}")
            return self._json(200, {"ok": True, "звонок": rec, "ставки": VOICE_RATES})
        return self._json(404, {"error": "не найдено"})


def main():
    port = PORT
    args = sys.argv[1:]
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    host = os.environ.get("DEMO_HOST", "0.0.0.0")
    srv = ThreadingHTTPServer((host, port), Handler)
    log(f"start port={port} llm={'on' if API_KEY else 'off'}")
    print(f"connector-agent demo: http://127.0.0.1:{port}  llm={'on' if API_KEY else 'OFF (правила)'}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
