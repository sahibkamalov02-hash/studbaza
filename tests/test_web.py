import asyncio
from datetime import date, timedelta

from aiohttp.test_utils import TestClient, TestServer

from studbaza import store as s, web
from studbaza.client_bot import Form
from studbaza.config import Config
from tests.test_client_bot import UID, Client

GOOD = dict(audience="Компания", service="Дизайн", description="Логотип для кофейни", contact="+998 90 000 00 00",
            deadline=(date.today() + timedelta(days=9)).isoformat())


def run(tmp_path, scenario):
    async def go():
        c = Client(tmp_path)
        clock = [2_000_000_000]
        c.store.now = lambda: clock[0]
        app = web.build_app(c.store, Config(tmp_path, bot_username="test_bot"))
        async with TestClient(TestServer(app)) as http:
            await scenario(http, c, clock)
        c.store.close()
    asyncio.run(go())


async def send(http, ip="1.1.1.1", **changes):
    return await http.post("/api/lead", json={**GOOD, **changes}, headers={"X-Forwarded-For": f"9.9.9.9, {ip}"})


def test_pages(tmp_path):
    async def go(http, c, clock):
        for path in ("/", "/privacy", "/static/style.css", "/static/form.js"):
            r = await http.get(path)
            assert r.status == 200 and "default-src 'self'" in r.headers["Content-Security-Policy"]
        text = await (await http.get("/")).text()
        assert "{{" not in text and "https://t.me/test_bot?start=site" in text and 'id="works"' not in text
        assert (await http.get("/static/../portfolio.json")).status == 404
    run(tmp_path, go)


def test_portfolio_is_escaped():
    out = web.portfolio_html([dict(image="a.jpg", alt='"x', title="<b>", text="&")])
    assert "&lt;b&gt;" in out and "&quot;x" in out


def test_lead_continues_in_bot(tmp_path):
    async def go(http, c, clock):
        url = (await (await send(http)).json())["url"]
        payload = url.split("start=")[1]
        assert len(payload) <= 64
        await c.say(f"/start {payload}")
        assert await c.dp.fsm.get_context(c.bot, UID, UID).get_state() == Form.files.state
        await c.tap("files_done")
        await c.tap("send")
        o = c.store.client_orders(UID)[0]
        assert (o["source"], o["description"], o["status"]) == ("site", GOOD["description"], s.NEW)
        await c.say(f"/start {payload}")
        assert "уже отправлена" in c.last().text
        clock[0] += s.LEAD_WAIT + 1
        assert c.store.report_lost_leads() == 0
        try:
            c.store.claim_lead(payload[2:], 99)
            assert False, "чужая заявка открылась"
        except s.OrderError:
            pass
    run(tmp_path, go)


def test_lost_lead_reported_once(tmp_path):
    async def go(http, c, clock):
        url = (await (await send(http)).json())["url"]
        await c.say(f"/start {url.split('start=')[1]}")  # открыл бота, но не отправил
        assert c.store.report_lost_leads() == 0
        clock[0] += s.LEAD_WAIT + 1
        assert (c.store.report_lost_leads(), c.store.report_lost_leads()) == (1, 0)
        assert GOOD["contact"] in c.store.outbox_due("staff")[0]["data"]
    run(tmp_path, go)


def test_bad_input(tmp_path):
    async def go(http, c, clock):
        r = await send(http, audience="x", service=1, description="", contact="", deadline="2020-01-01")
        assert r.status == 422 and len((await r.json())["errors"]) == 5
        assert (await http.post("/api/lead", data=GOOD)).status == 415
        for body in ("[]", "{", '"x"'):
            assert (await http.post("/api/lead", data=body, headers={"Content-Type": "application/json"})).status == 400
        assert (await send(http, description="x" * 40000)).status == 413
        assert (await send(http, website="spam")).status == 200
        assert not c.store._all("SELECT * FROM leads")
    run(tmp_path, go)


def test_rate_limit_by_real_ip(tmp_path):
    async def go(http, c, clock):
        codes = [(await send(http)).status for _ in range(web.PER_IP + 1)]
        assert codes == [200] * web.PER_IP + [429]
        assert (await send(http, ip="2.2.2.2")).status == 200
    run(tmp_path, go)
