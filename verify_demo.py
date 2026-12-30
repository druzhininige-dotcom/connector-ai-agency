# -*- coding: utf-8 -*-
"""Проверка демо-стенда CONNECTOR — АГЕНТ (независимая, на своём экземпляре сервера).

Запуск:  python verify_demo.py
Код возврата 0 — все проверки прошли; 1 — есть дефекты (печатается список).

Сервер поднимается на отдельном порту 8899 со своими файлами (DEMO_LEADS, DEMO_USAGE,
DEMO_PRICE, DEMO_BOOKINGS, DEMO_STATS, DEMO_LOG), поэтому настоящие заявки не засоряются.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
PORT = 8899
HOST = "127.0.0.1"
ROOT = f"http://{HOST}:{PORT}"
IP_LIMIT = 10

fails = []
oks = []


def check(cond, name, detail=""):
    if cond:
        oks.append(name)
    else:
        fails.append(f"{name} — {detail}")


def http(method, path, body=None, timeout=45):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(ROOT + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex((HOST, port)) != 0


def chat(text):
    st, body = http("POST", "/api/chat", {"messages": [{"role": "user", "content": text}]})
    return st, json.loads(body) if body.startswith("{") else {}


def main():
    tmp = tempfile.mkdtemp(prefix="demo_verify_")
    env = dict(os.environ)
    env.update({
        "DEMO_PORT": str(PORT),
        "DEMO_LEADS": os.path.join(tmp, "leads.json"),
        "DEMO_USAGE": os.path.join(tmp, "usage.json"),
        "DEMO_PRICE": os.path.join(tmp, "price.json"),
        "DEMO_BOOKINGS": os.path.join(tmp, "bookings.json"),
        "DEMO_STATS": os.path.join(tmp, "stats.json"),
        "DEMO_CRM": os.path.join(tmp, "crm.json"),
        "DEMO_KB": os.path.join(tmp, "kb.json"),
        "DEMO_WINBACK": os.path.join(tmp, "winback.json"),
        "DEMO_VOICE": os.path.join(tmp, "voice.json"),
        "DEMO_LOG": os.path.join(tmp, "server.log"),
        "DEMO_VISITS": os.path.join(tmp, "visits.json"),
        "DEMO_NO_NOTIFY": "1",
        "DEMO_MAX_IP_HOUR": str(IP_LIMIT),
        "DEMO_MAX_PER_DAY": "120",
    })
    if not port_free(PORT):
        print(f"ОТКАЗ: порт {PORT} занят, освободите его и повторите")
        return 1
    proc = subprocess.Popen([sys.executable, os.path.join(BASE, "demo_server.py")], cwd=BASE, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(40):
            time.sleep(0.5)
            try:
                st, body = http("GET", "/api/health", timeout=5)
                if st == 200:
                    up = True
                    break
            except Exception:  # noqa: BLE001
                pass
        if not up:
            print("ОТКАЗ: тестовый сервер не поднялся")
            return 1

        st, health = http("GET", "/api/health")
        hj = json.loads(health)
        check(st == 200 and hj.get("ok") is True, "health отвечает ok")
        check(hj.get("лимит_в_день") == 120, "лимит из окружения применён", str(hj))

        # ---- 1. страница, бренд, цены (цены не тронуты) ----
        st, page = http("GET", "/")
        check(st == 200, "GET / код 200", str(st))
        check("ИИ-агент отвечает клиентам" in page, "заголовок на странице")
        check("<b>CONNECTOR</b>" in page and "АГЕНТ" in page, "бренд CONNECTOR — АГЕНТ на странице")
        check("<title>CONNECTOR — АГЕНТ" in page, "название в title")
        check('mark-v2.png' in page and 'class="lb"' in page, "логотип-знак в шапке (mark-v2.png)")
        for num in ("15 000 ₽", "60 000 ₽", "120 000–250 000 ₽", "10 000 ₽/мес"):
            check(num in page, f"цена на странице: {num}")
        check('id="chat-form"' in page and 'id="leadform"' in page, "виджет чата и форма заявки")
        check("fetch('api/chat'" in page and "fetch('api/lead'" in page,
              "страница ходит в api/chat и api/lead (относительные пути)")
        check("емо Кухни" in page, "демо-агент подписан «Демо Кухни»")
        check(len(page.encode("utf-8")) > 15000, "страница не обрезана", str(len(page)))

        # ---- 2. показ тестов по всем 10 пунктам ----
        for n in range(1, 11):
            check(f'data-tab="{n}"' in page, f"вкладка демо №{n} есть")
            check(f'data-pane="{n}"' in page, f"панель демо №{n} есть")
        check(page.count('class="pane') >= 10, "десять панелей-демо", str(page.count('class="pane')))
        check("<h2>10." not in page and "10. Голосовой модуль</h3>" in page, "пункт 10 описан в списке сценариев")
        check("7. Заявка сразу в CRM" in page and "8. База знаний" in page
              and "9. Возврат" in page and "10. Голосовой модуль" in page, "новые 4 пункта в списке сценариев")
        check("Проверьте каждый пункт сами" in page, "заголовок блока проверки")
        check("api/slots" in page and "api/booking" in page, "запись на замер ходит в API")
        check("api/digest" in page, "сводка ходит в api/digest")
        check("api/price" in page, "прайс из таблицы ходит в api/price")
        check('id="manager-card"' in page and 'id="b-confirm"' in page and 'id="reminder"' in page,
              "блоки карточки заявки, подтверждения и напоминания")

        # ---- 3. формула калькулятора (цены как были) ----
        m = re.search(r"var\s+sum\s*=\s*(\d+)\s*\+\s*\(\s*n\s*-\s*1\s*\)\s*\*\s*(\d+)\s*;", page)
        check(m is not None, "формула калькулятора найдена в коде страницы")
        if m:
            base, step = int(m.group(1)), int(m.group(2))
            check(base == 60000 and step == 45000, "коэффициенты 60 000 + 45 000", f"{base}, {step}")
            wait = {1: 60000, 2: 105000, 3: 150000, 4: 195000, 5: 240000, 6: 285000}
            for n, expect in wait.items():
                got = base + (n - 1) * step
                check(got == expect, f"калькулятор: {n} сценариев = {expect}", str(got))
            check(120000 <= base + 2 * step <= 250000, "3 сценария укладываются в коридор 120–250 тыс.")
        check("сопровождение: 10 000 ₽ в месяц" in page.lower(), "условие сопровождения прописано на странице")

        # ---- 4. агент отвечает по прайсу ----
        st, j = chat("Сколько стоит кухня 3 метра?")
        reply = j.get("reply", "")
        check(st == 200, "POST /api/chat код 200", str(st))
        check(len(reply) > 40, "агент вернул содержательный ответ", f"{len(reply)} знаков")
        check(("₽" in reply) or ("руб" in reply.lower()), "в ответе есть цена", reply[:120])
        check("135" in reply or "45 000" in reply, "ответ опирается на прайс (45 000/пог.м → 135 000 за 3 м)", reply[:160])
        check(isinstance(j.get("llm"), bool), "флаг llm в ответе")

        st, body = http("POST", "/api/chat", {"messages": []})
        check(st == 400, "пустой запрос к агенту → 400", str(st))
        st, body = http("POST", "/api/chat", {"messages": [{"role": "assistant", "content": "привет"}]})
        check(st == 400, "последнее сообщение не от пользователя → 400", str(st))

        # ---- 5. пункт 6: прайс из таблицы меняет ответы агента ----
        st, body = http("GET", "/api/price")
        pj = json.loads(body)
        check(st == 200 and pj.get("price", {}).get("кухня") == 45000, "GET /api/price: кухня = 45 000", body[:120])
        st, body = http("POST", "/api/price", {"price": {"кухня": 60000}})
        check(st == 200 and json.loads(body)["price"]["кухня"] == 60000, "POST /api/price: кухня = 60 000", body[:120])
        st, j = chat("Сколько стоит кухня 3 метра?")
        reply = j.get("reply", "")
        check(st == 200 and ("60 000" in reply or "60000" in reply or "180" in reply),
              "после смены прайса агент отвечает новой ценой", reply[:160])
        st, body = http("POST", "/api/price", {"price": {"кухня": "дорого"}})
        check(st == 400, "нечисловая цена отклоняется → 400", str(st))
        st, body = http("POST", "/api/price", {"reset": True})
        check(st == 200 and json.loads(body)["price"]["кухня"] == 45000, "сброс прайса → снова 45 000", body[:120])

        # ---- 6. пункт 2: слоты и запись ----
        st, body = http("GET", "/api/slots")
        slots = json.loads(body).get("slots", [])
        check(st == 200 and len(slots) == 12, "GET /api/slots: 12 слотов (3 дня × 4)", str(len(slots)))
        check(all((not s["занято"]) for s in slots), "сначала все слоты свободны")
        code0 = slots[0]["код"]
        st, body = http("POST", "/api/booking", {"slot": "", "name": "А", "phone": "123"})
        check(st == 400, "запись без времени → 400", str(st))
        st, body = http("POST", "/api/booking", {"slot": code0, "name": "Анна", "phone": "123"})
        check(st == 400, "запись без телефона → 400", str(st))
        st, body = http("POST", "/api/booking", {"slot": code0, "name": "Анна", "phone": "+7 914 000-11-22",
                                                 "address": "Владивосток, Светланская 1"})
        bj = json.loads(body)
        check(st == 200 and bj.get("id") == 1, "запись создана №1", body[:140])
        check("Анна" in bj.get("подтверждение", "") and "замер" in bj.get("подтверждение", "").lower(),
              "клиенту уходит подтверждение с именем", bj.get("подтверждение", "")[:120])
        st, body = http("GET", "/api/slots")
        taken = [s for s in json.loads(body)["slots"] if s["занято"]]
        check(len(taken) == 1 and taken[0]["код"] == code0, "занятое время помечено", str(taken))
        st, body = http("POST", "/api/booking", {"slot": code0, "name": "Пётр", "phone": "+7 914 000-33-44"})
        check(st == 409, "повторная запись на занятое время → 409", str(st))

        # ---- 7. пункт 3: заявка, карточка, таблица (без изменений) ----
        st, body = http("POST", "/api/lead", {"name": "Иван <script>alert(1)</script>", "contact": "+7 900 000-00-00",
                                               "text": "Проверка формы"})
        lj = json.loads(body)
        check(st == 200 and lj.get("id") == 1, "первая заявка получает №1", body[:120])
        card = lj.get("карточка", "")
        check("Заявка №1" in card and "Иван" in card and "Контакт:" in card, "карточка заявки для менеджера", card[:120])
        st, body = http("POST", "/api/lead", {"name": "", "contact": "x"})
        check(st == 400, "заявка без имени → 400", str(st))
        st, body = http("POST", "/api/lead", {"name": "Пётр", "contact": "tg @petr", "text": "вторая"})
        check(json.loads(body).get("id") == 2, "вторая заявка получает №2", body[:120])

        st, tab = http("GET", "/zayavki")
        check(st == 200, "GET /zayavki код 200", str(st))
        check("Всего заявок: 2" in tab, "счётчик заявок в таблице", tab[tab.find("Всего"):tab.find("Всего") + 40])
        check("&lt;script&gt;alert(1)&lt;/script&gt;" in tab, "имя с HTML экранировано")
        check("<script>alert(1)</script>" not in tab, "сырой скрипт в таблицу не попал")
        check("tg @petr" in tab, "вторая заявка в таблице")
        check(tab.rstrip().endswith("</html>"), "страница таблицы закрыта корректно")

        st, body = http("GET", "/api/leads")
        check(len(json.loads(body)["leads"]) == 2, "API отдаёт обе заявки")

        # ---- 8. пункт 4: сводка за день и напоминание ----
        st, body = http("GET", "/api/digest")
        dj = json.loads(body)
        dtext = dj.get("text", "")
        check(st == 200 and "Сводка за" in dtext, "сводка формируется", dtext[:120])
        check("Диалогов: 2" in dtext, "сводка считает диалоги (2)", dtext[:200])
        check("Заявок: 2" in dtext and "записей на замер: 1" in dtext, "сводка считает заявки и записи", dtext[:240])
        check("цена" in dtext, "сводка показывает частую тему (цена)", dtext[:240])
        check("Анна" in dj.get("напоминание", "") and "замер" in dj.get("напоминание", "").lower(),
              "напоминание собрано по последней записи", dj.get("напоминание", "")[:140])

        # ---- 8б. новые пункты: CRM, база знаний, возврат клиентов, голос ----
        st, body = http("GET", "/api/crm")
        cj = json.loads(body)
        check(st == 200 and cj.get("этапы") == ["Новая заявка", "Замер", "Заказ"], "CRM: три этапа воронки", body[:160])
        check(cj.get("сделки") == [], "CRM: сначала пусто")
        st, body = http("POST", "/api/crm", {"name": "Олег", "contact": "+7 914 111-22-33",
                                             "need": "Кухня 3 метра", "сумма": "135 000"})
        cr = json.loads(body)
        check(st == 200 and isinstance(cr.get("id"), int) and cr["id"] >= 1041, "CRM: сделка создана, номер из воронки", body[:160])
        DID = cr.get("id")
        deal = cr.get("сделка", {})
        check(deal.get("этап") == "Новая заявка" and deal.get("сумма") == 135000,
              "CRM: этап и сумма разобраны", str(deal)[:160])
        check("amocrm.ru/api/v4/leads" in cr.get("вебхук", {}).get("запрос", ""),
              "CRM: показан запрос к amoCRM API", str(cr.get("вебхук", {}).get("запрос"))[:120])
        hook = json.dumps(cr.get("вебхук", {}).get("тело", {}), ensure_ascii=False)
        check("Олег" in hook and "PHONE" in hook and "CONNECTOR" in hook,
              "CRM: в теле запроса имя, телефон и тег", hook[:200])
        check("Олег" in cr.get("карточка", "") and ("№%s" % DID) in cr.get("карточка", ""),
              "CRM: карточка сделки для менеджера", cr.get("карточка", "")[:140])
        st, body = http("POST", "/api/crm", {"name": "Без контакта"})
        check(st == 400, "CRM: без контакта → 400", str(st))
        st, body = http("POST", "/api/crm", {"id": DID, "этап": "Замер"})
        mv = json.loads(body)
        check(st == 200 and mv.get("воронка", {}).get("Замер") and not mv["воронка"].get("Новая заявка"),
              "CRM: сделка переехала на этап «Замер»", body[:240])
        st, body = http("POST", "/api/crm", {"id": DID, "этап": "Выдуманный"})
        check(st == 400, "CRM: неизвестный этап → 400", str(st))
        st, body = http("POST", "/api/crm", {"id": 99, "этап": "Заказ"})
        check(st == 404, "CRM: несуществующая сделка → 404", str(st))
        st, body = http("GET", "/api/crm")
        check(len(json.loads(body).get("сделки", [])) == 1, "CRM: сделка сохранилась в файле")

        st, body = http("GET", "/api/kb")
        kj = json.loads(body)
        check(st == 200 and kj.get("всего") == 0 and kj.get("лимит_документов") == 5, "База знаний: сначала пусто", body[:140])
        st, body = http("POST", "/api/kb", {"название": "Короткий", "текст": "мало"})
        check(st == 400, "База знаний: слишком короткий текст → 400", str(st))
        KB_DOC = ("Доставка по городу — бесплатно при заказе от 30 000 ₽.\n"
                  "Доставка за город — 50 ₽ за километр от города.\n"
                  "Подъём мебели без лифта — 350 ₽ за этаж.\n"
                  "Гарантия на корпус и фурнитуру — 24 месяца, на фасады — 18 месяцев.\n"
                  "Сборка после доставки — бесплатно, в день доставки.\n"
                  "Повторный замер при изменении проекта — бесплатно.")
        st, body = http("POST", "/api/kb", {"название": "Памятка «Доставка и гарантия»", "текст": KB_DOC})
        kb1 = json.loads(body)
        check(st == 200 and kb1.get("документ", {}).get("фрагментов", 0) >= 2,
              "База знаний: документ разрезан на фрагменты", body[:200])
        st, body = http("POST", "/api/kb/ask", {"вопрос": "Сколько стоит доставка за город?"})
        ka = json.loads(body)
        check(st == 200 and "50" in ka.get("фрагмент", ""),
              "База знаний: найден фрагмент про доставку за город", str(ka.get("фрагмент"))[:200])
        check("Памятка" in ka.get("источник", ""), "База знаний: указан источник", str(ka.get("источник")))
        check(len(ka.get("ответ", "")) > 10 and isinstance(ka.get("llm"), bool),
              "База знаний: ответ сформирован", str(ka.get("ответ"))[:200])
        st, body = http("POST", "/api/kb/ask", {"вопрос": ""})
        check(st == 400, "База знаний: пустой вопрос → 400", str(st))
        st, body = http("POST", "/api/kb/ask", {"вопрос": "Как сварить борщ?"})
        kz = json.loads(body)
        check(st == 200 and (kz.get("совпадений", 1) == 0 or kz.get("источник")),
              "База знаний: вопрос не по документу не падает", body[:200])
        for i in range(4):
            st, body = http("POST", "/api/kb", {"название": f"Док {i + 2}", "текст": KB_DOC + f"\nПункт {i + 2}."})
        st, body = http("POST", "/api/kb", {"название": "Лишний", "текст": KB_DOC})
        check(st == 400, "База знаний: шестой документ отклонён (лимит 5)", str(st))
        st, body = http("GET", "/api/kb")
        check(json.loads(body).get("всего") == 5, "База знаний: в базе ровно 5 документов", body[:160])

        st, body = http("GET", "/api/winback")
        wj = json.loads(body)
        check(st == 200 and len(wj.get("клиенты", [])) == 5 and wj.get("кампания") is None,
              "Возврат: 5 клиентов в демо-базе, кампании ещё нет", body[:160])
        st, body = http("POST", "/api/winback", {"запустить": True})
        wc = json.loads(body).get("кампания", {})
        msgs = wc.get("сообщения", [])
        check(st == 200 and len(msgs) == 5, "Возврат: 5 персональных сообщений", body[:200])
        check(all(m.get("текст") and m.get("клиент") in m.get("текст", "") for m in msgs),
              "Возврат: в каждом сообщении имя клиента", str(msgs[:1])[:220])
        check(any("45 000" in m.get("текст", "") or "₽" in m.get("текст", "") for m in msgs),
              "Возврат: сообщение опирается на текущий прайс", str(msgs[:1])[:220])
        check(str(wc.get("клиентов")) == "5" and "итог" in wc, "Возврат: кампания посчитана", str(wc.get("итог"))[:160])
        st, body = http("POST", "/api/winback", {"reset": True})
        check(st == 200 and json.loads(body).get("кампания") is None, "Возврат: кампания сброшена", body[:120])

        st, body = http("POST", "/api/voice/call", {"phone": "+7 914 000-11-22", "question": ""})
        check(st == 400, "Голос: без вопроса → 400", str(st))
        st, body = http("POST", "/api/voice/call", {"phone": "+7 914 000-11-22", "question": "Сколько стоит кухня 3 метра?"})
        vj = json.loads(body).get("звонок", {})
        check(st == 200 and vj.get("секунд", 0) > 0 and vj.get("длительность"), "Голос: звонок смоделирован", body[:200])
        tr = vj.get("транскрипт", [])
        check(len(tr) >= 2 and any(x.get("роль") == "клиент" for x in tr) and any(x.get("роль") == "агент" for x in tr),
              "Голос: расшифровка с репликами клиента и агента", str(tr)[:200])
        check("₽/мин" in vj.get("формула", "") and vj.get("стоимость", 0) > 0,
              "Голос: показана формула стоимости", str(vj.get("формула")))
        try:
            sec = float(vj.get("секунд", 0))
            cost = float(vj.get("стоимость", 0))
            check(abs(cost - round(sec / 60.0 * 6, 2)) < 0.011, "Голос: стоимость = минуты × 6 ₽ (пересчёт)",
                  f"{sec} с → {cost}")
        except Exception as e:  # noqa: BLE001
            check(False, "Голос: пересчёт стоимости", str(e))
        st, body = http("GET", "/api/voice/rates")
        vr = json.loads(body)
        check(st == 200 and len(vr.get("ставки", [])) >= 4 and "14" in vr.get("коридор", ""),
              "Голос: таблица рыночных ставок отдаётся", body[:160])

        st, body = http("GET", "/otchet")
        check(st == 200, "GET /otchet код 200", str(st))
        check("Зарубежный рынок" in body and "Что добавить в оффер" in body, "отчёт: ключевые разделы на месте")
        check(body.count("<li>") >= 28 or len(re.findall(r'href="https?://', body)) >= 28,
              "отчёт: все 28 источников со ссылками", str(len(re.findall(r'href="https?://', body))))
        check('id="vc">' in body, "отчёт: место для числа проверок есть")
        check("todo" not in body.lower() and "lorem" not in body.lower(), "отчёт: нет заглушек")
        check('href="/demo/"' in body, "отчёт ведёт на демо-стенд")

        # ---- 8б. доработки: согласие, документы, вопросы, окупаемость, превью, контакты ----
        st, page2 = http("GET", "/")
        check(st == 200 and 'name="description"' in page2, "главная: meta description есть")
        check('property="og:image"' in page2 and "og.png" in page2, "главная: превью для мессенджеров (og:image)")
        check(page2.count('type="checkbox" required') >= 3, "формы: галочка согласия в 3 формах",
              str(page2.count('type="checkbox" required')))
        check('href="politika.html"' in page2 and 'href="oferta.html"' in page2, "ссылки на политику и оферту")
        check(page2.count("<details>") >= 6, "частые вопросы: не меньше 6", str(page2.count("<details>")))
        check('id="pb-a"' in page2 and 'id="pb-profit"' in page2 and "окупится" in page2.lower(),
              "калькулятор окупаемости на месте")
        check('href="https://t.me/druzh_hermes_bot"' in page2 and "max.ru/se1000013146_bot" in page2,
              "контакты: Telegram и MAX")
        st, pol = http("GET", "/politika.html")
        check(st == 200 and "152-ФЗ" in pol and "персональных данных" in pol, "политика конфиденциальности отдаётся", str(st))
        st, of = http("GET", "/oferta.html")
        check(st == 200 and "оферт" in of.lower() and "60 000 ₽" in of and "Мой налог" in of, "оферта и оплата отдаются", str(st))
        import struct
        wh = None
        try:
            wh = struct.unpack(">II", open(os.path.join(BASE, "site", "og.png"), "rb").read(24)[16:24])
        except Exception:  # noqa: BLE001
            pass
        check(wh == (1200, 630), "og.png 1200×630 на диске", str(wh))
        st, vh = http("GET", "/api/visits")
        check(st == 200 and "всего" in vh, "счётчик посещений /api/visits", vh[:120])

        # ---- 9. лимит на адрес (после 4 обращений к агенту) ----
        codes = []
        for _ in range(IP_LIMIT - 2 + 1):
            st, _j = chat("Какие сроки изготовления?")
            codes.append(st)
        check(codes == [200] * (IP_LIMIT - 2) + [429],
              f"лимит сообщений с адреса срабатывает ровно на {IP_LIMIT + 1}-м (429)", str(codes))

        st, body = http("GET", "/nope")
        check(st == 404, "неизвестный адрес → 404", str(st))
        st, body = http("GET", "/../demo_server.py")
        check(st == 404, "выход из папки закрыт", str(st))

        # ---- 10. файлы на диске ----
        leads = json.load(open(env["DEMO_LEADS"], encoding="utf-8"))
        check(len(leads) == 2 and leads[0]["имя"].startswith("Иван"), "заявки легли в файл")
        u = json.load(open(env["DEMO_USAGE"], encoding="utf-8"))
        check(u.get("запросов", 0) >= 1, "счётчик обращений к модели пишется", str(u))
        bookings = json.load(open(env["DEMO_BOOKINGS"], encoding="utf-8"))
        check(len(bookings) == 1 and bookings[0]["имя"] == "Анна", "запись легла в файл", str(bookings)[:140])
        stats = json.load(open(env["DEMO_STATS"], encoding="utf-8"))
        check(stats.get("заявок") == 2 and stats.get("записей") == 1, "статистика сводки пишется", str(stats)[:160])
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"ПРОЙДЕНО: {len(oks)}")
    for f in fails:
        print("ДЕФЕКТ:", f)
    print("ИТОГ:", "OK" if not fails else f"ДЕФЕКТОВ {len(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
