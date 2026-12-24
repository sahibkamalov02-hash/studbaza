"""Рабочий бот через настоящий диспетчер aiogram с поддельным Telegram."""
import asyncio
from datetime import datetime

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Document, Message, Update, User

from studbaza import staff_bot as sb, store as s, texts as t
from studbaza.config import Config
from tests.test_client_bot import FakeTelegram

C, OWNER, AUTHOR, OTHER = 10, 1, 20, 30
CHAT, CHANNEL = -100, -200


class Staff:
    def __init__(self, tmp_path):
        self.tg = FakeTelegram()
        self.bot = Bot("2:test", session=self.tg)
        self.store = s.Store(tmp_path)
        self.cfg = Config(tmp_path, admin_chat_id=CHAT, team_channel_id=CHANNEL)
        self.dp = sb.build_dispatcher(self.store, self.cfg)
        self.store.ensure_owner(OWNER)
        self.store.upsert_client(C, "Клиент Секретный")
        self.n = 0

    def msg(self, uid, chat=None, **kw):
        self.n += 1
        return Message(message_id=self.n, date=datetime.now(), from_user=User(id=uid, is_bot=False, first_name=f"U{uid}"),
                       chat=Chat(id=chat or uid, type="supergroup" if chat else "private"), **kw)

    async def feed(self, **kw):
        await self.dp.feed_update(self.bot, Update(update_id=self.n, **kw))

    async def say(self, uid, text): await self.feed(message=self.msg(uid, text=text))

    async def file(self, uid, name="w.zip"):
        await self.feed(message=self.msg(uid, document=Document(file_id="f", file_unique_id="f", file_name=name)))

    async def tap(self, uid, data, chat=None):
        m = self.msg(uid, chat, text="кнопки")
        await self.feed(callback_query=CallbackQuery(id="1", from_user=m.from_user, chat_instance="1", data=data, message=m))

    async def flush(self): await sb.flush_outbox(self.bot, self.store, self.cfg)

    def sent(self, chat): return [m.text for n, m in self.tg.calls if n == "SendMessage" and m.chat_id == chat]

    def alert(self): return [m.text for n, m in self.tg.calls if n == "AnswerCallbackQuery"][-1]

    def docs(self, chat): return [m.document.filename for n, m in self.tg.calls if n == "SendDocument" and m.chat_id == chat]

    def order(self):
        i = self.store.start_draft(C)
        self.store.add_task_file(i, C, self.store.save_bytes("task.pdf", b"t"))
        self.store.submit_order(i, C, "Студент", "Дизайн", "Описание", "01.02.2030")
        return i

    def receipt(self, i, body):
        self.store.submit_receipt(i, C, self.store.save_bytes("r.jpg", body))
        return self.store.pending_payment(i)["id"]

    def status(self, i): return self.store.order(i)["status"]

    async def join(self, uid):
        await self.say(uid, "/start")
        await self.say(uid, "Умею всё")
        await self.tap(OWNER, f"app_yes:{uid}", CHAT)


@pytest.fixture
def c(tmp_path):
    c = Staff(tmp_path)
    yield c
    c.store.close()


def test_full_path(c):
    async def go():
        await c.join(AUTHOR)
        i = c.order()
        await c.flush()
        assert any("🆕" in x for x in c.sent(CHAT)) and c.docs(CHAT) == ["task.pdf"]
        await c.tap(OWNER, f"price:{i}", CHAT)
        await c.say(OWNER, "дорого")
        assert c.status(i) == s.NEW
        await c.say(OWNER, "200 000")
        await c.say(OWNER, "300000")
        assert c.status(i) == s.NEW
        await c.say(OWNER, "120 000")
        assert c.store.order(i)["author_fee"] == 120_000
        assert c.store.order(i)["price"] == 200_000
        p = c.receipt(i, b"1")
        await c.tap(OWNER, f"paid:{p}", CHAT)
        assert c.status(i) == s.PREPAY_CHECK
        await c.tap(OWNER, f"paid_yes:{p}", CHAT)
        await c.flush()
        post = c.sent(CHANNEL)[-1]
        assert "Описание" in post and "Секретный" not in post and "200" not in post and "120 000 сум" in post

        await c.tap(AUTHOR, f"take:{i}", CHANNEL)
        await c.flush()
        assert "Заказ ваш" in "".join(c.sent(AUTHOR)) and c.docs(AUTHOR) == ["task.pdf"]
        await c.tap(AUTHOR, f"write:{i}")
        await c.file(AUTHOR)
        assert not c.store.history(i)
        await c.say(AUTHOR, "Уточните цвет")
        assert c.store.history(i)[0]["sender"] == "author"

        await c.tap(AUTHOR, f"work:{i}")
        await c.tap(AUTHOR, "work_send")
        assert c.status(i) == s.IN_PROGRESS
        await asyncio.gather(c.file(AUTHOR, "a"), c.file(AUTHOR, "b"))
        await c.tap(AUTHOR, "work_send")
        assert c.status(i) == s.WORK_CHECK

        await c.tap(OWNER, f"approve:{i}", CHAT)
        assert c.status(i) == s.WORK_CHECK
        await c.file(OWNER, "work.zip")  # поддельный Telegram отдаёт те же байты: это сама работа
        assert c.status(i) == s.WORK_CHECK and "сама работа" in c.sent(OWNER)[-1]
        c.store.approve_work(i, OWNER, c.store.save_bytes("p.png", b"preview"))
        await c.tap(OWNER, f"paid_yes:{c.receipt(i, b'2')}", CHAT)
        assert c.status(i) == s.DELIVERED
    asyncio.run(go())


def test_outsiders_and_authors_cannot_use_admin_buttons(c):
    async def go():
        await c.join(AUTHOR)
        i = c.order()
        c.store.set_price(i, OWNER, 100, 60)
        p = c.receipt(i, b"1")
        for uid in (OTHER, AUTHOR):
            for data in (f"paid:{p}", f"paid_yes:{p}", f"ask:reject:{p}", f"order:{i}", f"files:{i}", f"hist:{i}",
                         f"approve:{i}", f"release:{i}", f"role:admin:{uid}", f"access:blocked:{AUTHOR}"):
                await c.tap(uid, data, CHAT)
                assert "Нет доступа" in c.alert(), data
        assert c.status(i) == s.PREPAY_CHECK
        c.store.confirm_payment(p, OWNER)
        await c.tap(OTHER, f"take:{i}", CHANNEL)
        assert c.status(i) == s.OPEN
    asyncio.run(go())


def test_two_authors_one_order(c):
    async def go():
        await c.join(AUTHOR)
        await c.join(OTHER)
        i = c.order()
        c.store.set_price(i, OWNER, 100, 60)
        c.store.confirm_payment(c.receipt(i, b"1"), OWNER)
        await c.tap(AUTHOR, f"take:{i}", CHANNEL)
        for data in (f"take:{i}", f"mine:{i}", f"myfiles:{i}", f"myhist:{i}", f"write:{i}", f"work:{i}", f"task:{i}"):
            await c.tap(OTHER, data)
            assert "Этот заказ" in c.alert(), data
        c.store.add_work_file(i, AUTHOR, c.store.save_bytes("old", b"old"))
        await c.tap(OWNER, f"release:{i}")
        await c.tap(OTHER, f"take:{i}")
        assert c.store.order(i)["author_id"] == OTHER
        assert not c.store.order_files(i, "result")
    asyncio.run(go())


def test_blocked_author_loses_access_mid_step(c):
    async def go():
        await c.join(AUTHOR)
        i = c.order()
        c.store.set_price(i, OWNER, 100, 60)
        c.store.confirm_payment(c.receipt(i, b"1"), OWNER)
        await c.tap(AUTHOR, f"take:{i}")
        await c.tap(AUTHOR, f"write:{i}")
        await c.tap(OWNER, f"access:blocked:{AUTHOR}")
        await c.say(AUTHOR, "привет")
        assert not c.store.history(i)
        await c.flush()
        c.store.message_from_client(i, C, "где работа?")
        before = len(c.sent(AUTHOR))
        await c.flush()
        assert len(c.sent(AUTHOR)) == before and "нет доступа" in c.sent(CHAT)[-1]
    asyncio.run(go())


def test_roles(c):
    async def go():
        await c.join(AUTHOR)
        await c.join(OTHER)
        await c.tap(OWNER, f"role:admin:{AUTHOR}")
        assert c.store.is_staff(AUTHOR, s.ADMIN)
        for data in (f"role:admin:{OTHER}", f"access:blocked:{OWNER}", f"role:author:{AUTHOR}"):
            await c.tap(AUTHOR, data)
            assert "только владелец" in c.alert()
        await c.tap(AUTHOR, f"access:blocked:{OTHER}")
        assert not c.store.is_staff(OTHER)
        for uid in (OWNER, AUTHOR):
            await c.say(uid, t.BTN_TEAM)
            assert c.sent(uid)[-1] == "Команда:"
            for x in (OWNER, AUTHOR, OTHER):
                await c.tap(uid, f"member:{x}")
    asyncio.run(go())


def test_help_answer_and_refund_reach_client(c):
    async def go():
        from studbaza import client_bot as cb
        i = c.order()
        c.store.set_price(i, OWNER, 100, 60)
        c.store.confirm_payment(c.receipt(i, b"1"), OWNER)
        c.store.call_human(C, "Помогите")
        await c.flush()
        await c.tap(OWNER, f"ask:answer:{C}", CHAT)
        await c.say(OWNER, "Уже решаем")
        await c.tap(OWNER, f"ask:refund:{i}", CHAT)
        await c.say(OWNER, "Нет автора")
        assert c.status(i) == s.CANCELLED
        await cb.flush_outbox(c.bot, c.store)
        assert "Уже решаем" in c.sent(C)[-2] and "Нет автора" in c.sent(C)[-1]
    asyncio.run(go())


def test_every_order_card_opens(c):
    async def go():
        await c.join(AUTHOR)
        i = c.order()
        c.store.db.execute("UPDATE orders SET author_id=?, price=100", (AUTHOR,))
        for st in t.STATUS:
            c.store.db.execute("UPDATE orders SET status=?", (st,))
            await c.tap(OWNER, f"order:{i}")
            await c.tap(AUTHOR, f"mine:{i}")
            await c.say(OWNER, t.BTN_ALL)
            await c.say(AUTHOR, t.BTN_MY)
            await c.say(AUTHOR, t.BTN_FREE)
        await c.tap(OWNER, f"files:{i}")
        await c.tap(OWNER, f"hist:{i}")
        assert c.docs(OWNER) == ["task.pdf"]
    asyncio.run(go())


def test_all_staff_notices_render(c):
    """Каждое уведомление, которое умеет создавать store, должно иметь текст."""
    import inspect, re
    kinds = set(re.findall(r'_notify\("staff", "(\w+)"', inspect.getsource(s))) | {"app_accepted", "app_rejected"}
    i = c.order()
    c.store.apply(AUTHOR, "А", None, "о себе")
    c.store.db.execute("UPDATE orders SET author_id=?", (AUTHOR,))
    data = dict(part="final", amount=1, payment_id=1, staff_id=AUTHOR, text="x",
                contact="c", audience="a", service="s", description="d", deadline="d")
    for kind in kinds:
        item = dict(kind=kind, order_id=i, client_id=C)
        assert sb.render_notice(c.store, c.cfg, item, data)[1]
