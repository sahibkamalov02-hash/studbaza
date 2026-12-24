"""Сайт: страницы и приём заявок. Запуск: python -m studbaza.web"""
import html
import json
import logging
import time
from collections import deque
from datetime import date, datetime
from pathlib import Path

from aiohttp import web

from . import config, store as s, texts as t

SITE = Path(__file__).parent.parent / "site"
PER_IP, PER_SITE, HOUR = 5, 100, 3600  # заявок в час с одного адреса и всего
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}

STORE, CFG, HITS = web.AppKey("store", s.Store), web.AppKey("cfg", config.Config), web.AppKey("hits", deque)


def portfolio_html(works):
    """Работы из site/portfolio.json. Пока их нет, раздела на сайте тоже нет."""
    if not works:
        return ""
    e = html.escape
    cards = "".join(
        f'<li class="work"><img src="/static/works/{e(w["image"])}" alt="{e(w["alt"])}" loading="lazy">'
        f'<h3>{e(w["title"])}</h3><p>{e(w["text"])}</p></li>' for w in works)
    return ('<section class="wrap block" id="works"><h2>Наши работы</h2>'
            f'<p class="lead">Показываем с согласия заказчиков.</p><ul class="works">{cards}</ul></section>')


def page(name, cfg):
    def options(items):
        return "".join(f"<option>{html.escape(x)}</option>" for x in items)

    text = (SITE / name).read_text("utf-8")
    works = json.loads((SITE / "portfolio.json").read_text("utf-8"))
    for key, value in {
        "BOT": html.escape(f"https://t.me/{cfg.bot_username}?start=site"),
        "AUDIENCES": options(t.AUDIENCES),
        "SERVICES": options(t.SERVICES),
        "DAYS": str(s.REVISION_DAYS),
        "WORKS": portfolio_html(works),
    }.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def check_lead(data, today):
    """Возвращает (поля заявки, ошибки по полям)."""
    def text(key):
        value = data.get(key)
        return value.strip() if isinstance(value, str) else ""

    lead = {k: text(k) for k in (*s.LEAD_FIELDS, "contact")}
    errors = {}
    if lead["audience"] not in t.AUDIENCES:
        errors["audience"] = "Выберите, кто вы"
    if lead["service"] not in t.SERVICES:
        errors["service"] = "Выберите услугу"
    if not 10 <= len(lead["description"]) <= 3000:
        errors["description"] = "Опишите задачу: от 10 до 3000 знаков"
    if not 5 <= len(lead["contact"]) <= 100:
        errors["contact"] = "Укажите телефон или @имя в Telegram"
    try:
        deadline = date.fromisoformat(lead["deadline"])
        if not today <= deadline <= today.replace(year=today.year + 3, day=1):
            raise ValueError
        lead["deadline"] = deadline.strftime("%d.%m.%Y")
    except ValueError:
        errors["deadline"] = "Выберите дату не раньше сегодняшней"
    return lead, errors


def allowed(hits, ip, now):
    while hits and hits[0][0] < now - HOUR:
        hits.popleft()
    if len(hits) >= PER_SITE or sum(h[1] == ip for h in hits) >= PER_IP:
        return False
    hits.append((now, ip))
    return True


async def add_lead(request):
    if request.content_type != "application/json":  # чужой сайт не сможет отправить форму от имени посетителя
        raise web.HTTPUnsupportedMediaType
    try:
        data = await request.json()
    except ValueError:
        raise web.HTTPBadRequest
    if not isinstance(data, dict):
        raise web.HTTPBadRequest
    if data.get("website"):  # скрытое поле заполняют только спам-программы
        return web.json_response({"url": request.app[CFG].bot_username and f"https://t.me/{request.app[CFG].bot_username}"})
    lead, errors = check_lead(data, datetime.now(config.TASHKENT).date())
    if errors:
        return web.json_response({"errors": errors}, status=422)
    # сервер слушает только localhost, адрес посетителя последним дописывает Caddy
    ip = request.headers.get("X-Forwarded-For", request.remote or "").split(",")[-1].strip()
    if not allowed(request.app[HITS], ip, time.monotonic()):
        return web.json_response({"message": "Слишком много заявок подряд. Напишите нам в Telegram."}, status=429)
    token = request.app[STORE].add_lead(**lead)
    return web.json_response({"url": f"https://t.me/{request.app[CFG].bot_username}?start=w_{token}"})


async def index(request):
    return web.Response(text=page("index.html", request.app[CFG]), content_type="text/html")


async def privacy(request):
    return web.Response(text=page("privacy.html", request.app[CFG]), content_type="text/html")


async def add_headers(request, response):
    response.headers.update(HEADERS)


def build_app(store, cfg):
    app = web.Application(client_max_size=32 * 1024)
    app[STORE], app[CFG], app[HITS] = store, cfg, deque()
    app.router.add_get("/", index)
    app.router.add_get("/privacy", privacy)
    app.router.add_post("/api/lead", add_lead)
    app.router.add_static("/static", SITE / "static")
    app.on_response_prepare.append(add_headers)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if not cfg.bot_username:
        raise SystemExit("Заполните CLIENT_BOT_USERNAME в файле .env")
    web.run_app(build_app(s.Store(cfg.data_dir), cfg), host="127.0.0.1", port=cfg.site_port, access_log=None)


if __name__ == "__main__":
    main()
