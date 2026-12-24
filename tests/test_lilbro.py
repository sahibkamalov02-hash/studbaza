"""Lilbro через настоящий SDK, но с поддельным сервером Claude API."""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestServer

from studbaza import store as s, texts as t
from studbaza.client_bot import Ask, Form
from studbaza.lilbro import Lilbro
from tests.test_client_bot import UID, Client

ORDER = dict(audience="Студент", service="Дизайн", description="Логотип кафе", deadline="01.02.2090")


def text(x): return {"type": "text", "text": x}
def tool(name, **kw): return {"type": "tool_use", "id": "toolu_1", "name": name, "input": kw}


def run(tmp_path, scenario, model="claude-opus-5-6", limit=40):
    async def go():
        api = type("Api", (), dict(requests=[], answers=[], hook=None))()

        async def handle(request):
            api.requests.append((await request.json(), request.headers))
            if api.hook:
                await api.hook()
            answer = api.answers.pop(0)
            if isinstance(answer, int):
                return web.json_response({"type": "error", "error": {"type": "x", "message": "x"}}, status=answer)
            stop, content = answer
            return web.json_response(dict(id="msg_1", type="message", role="assistant", model=model, content=content,
                                          stop_reason=stop, stop_sequence=None, usage=dict(input_tokens=1, output_tokens=1)))

        app = web.Application()
        app.router.add_post("/v1/messages", handle)
        async with TestServer(app) as server:
            lilbro = Lilbro("test", model, limit, base_url=str(server.make_url("")).rstrip("/"))
            lilbro.client = lilbro.client.with_options(max_retries=0)
            c = Client(tmp_path, lilbro)
            c.fsm = lambda: c.dp.fsm.get_context(c.bot, UID, UID)
            await c.say("/start")
            await scenario(c, api)
            c.store.close()
    asyncio.run(go())


def test_answer_history_and_request(tmp_path):
    async def go(c, api):
        c.store.upsert_client(77, "Чужой")
        c.store.submit_order(c.store.start_draft(77), 77, "Студент", "Дизайн", "x", "03.03.2077")
        api.answers = [("end_turn", [text("Привет!")]), ("end_turn", [text("50%")])]
        await c.say("Привет")
        await c.say("Какая предоплата?")
        assert c.last().text == "50%"
        body, headers = api.requests[1]
        assert [m["content"] for m in body["messages"]] == ["Привет", "Привет!", "Какая предоплата?"]
        assert body["system"][0] == api.requests[0][0]["system"][0]
        assert "03.03.2077" not in str(body)
        assert body["fallbacks"] == "default" and "server-side-fallback" in headers["anthropic-beta"]
    run(tmp_path, go)


def test_haiku_request_has_no_fallbacks(tmp_path):
    async def go(c, api):
        api.answers = [("end_turn", [text("Да")])]
        await c.say("Вы тут?")
        assert "fallbacks" not in api.requests[0][0]
    run(tmp_path, go, model="claude-haiku-5-5")


def test_order_is_sent_only_by_client(tmp_path):
    async def go(c, api):
        api.answers = [("tool_use", [text("Отлично."), tool("propose_order", **ORDER)])]
        await c.say("Студент, логотип кафе к 1 февраля 2090")
        assert await c.fsm().get_state() == Form.files.state
        assert not c.store.client_orders(UID) and not c.staff_kinds()
        await c.tap("files_done")
        assert "Логотип кафе" in c.last().text
        await c.tap("send")
        assert c.store.client_orders(UID)[0]["status"] == s.NEW and c.staff_kinds() == ["new_order"]
    run(tmp_path, go)


def test_past_deadline_and_busy_client(tmp_path):
    async def go(c, api):
        api.answers = [("tool_use", [tool("propose_order", **{**ORDER, "deadline": "01.01.2020"})]),
                       ("tool_use", [tool("propose_order", **ORDER)])]
        await c.say("Нужен логотип")
        assert "К какому числу" in c.last().text and await c.fsm().get_state() is None

        async def client_presses_help(): await c.fsm().set_state(Ask.help)
        api.hook = client_presses_help
        await c.say("К 1 февраля")
        assert await c.fsm().get_state() == Ask.help.state
    run(tmp_path, go)


def test_complaint_goes_to_human(tmp_path):
    async def go(c, api):
        api.answers = [("tool_use", [tool("call_human", summary="Просит возврат")])]
        await c.say("Верните деньги!")
        assert c.staff_kinds() == ["help"] and c.last().text == t.LILBRO_HUMAN
        assert "Верните деньги!" in c.store.outbox_due("staff")[0]["data"]
    run(tmp_path, go)


def test_failures_are_polite(tmp_path):
    async def go(c, api):
        # при сбое или отказе вызовы инструментов не выполняются
        api.answers = [401, 429, 500, ("refusal", []), ("schema_enforcement_failed", [tool("call_human", summary="x")]),
                       ("end_turn", [])]
        while api.answers:
            await c.say("Вопрос")
            assert c.last().text == t.LILBRO_DOWN
        assert not c.staff_kinds()
    run(tmp_path, go)


def test_daily_limit_holds_for_parallel_messages(tmp_path):
    async def go(c, api):
        api.answers = [("end_turn", [text("Ок")])] * 10
        await asyncio.gather(*(c.say(f"Вопрос {i}") for i in range(8)))
        assert len(api.requests) == 3 and c.last().text == t.LILBRO_LIMIT
    run(tmp_path, go, limit=3)


def test_menu_and_forms_do_not_call_lilbro(tmp_path):
    async def go(c, api):
        await c.say(t.BTN_RULES)
        await c.say(t.BTN_NEW)
        await c.say("текст вместо кнопки")
        await c.say(t.BTN_HELP)
        await c.say("Вопрос админу")
        assert not api.requests and c.staff_kinds() == ["help"]
    run(tmp_path, go)


def test_without_key_bot_works(tmp_path):
    async def go():
        c = Client(tmp_path)
        await c.say("/start")
        await c.say("Привет")
        assert "меню" in c.last().text
    asyncio.run(go())
