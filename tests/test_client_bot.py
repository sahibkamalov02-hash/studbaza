"""Весь путь клиента через настоящий диспетчер aiogram, но с поддельным Telegram."""
import asyncio
import re
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import (CallbackQuery, Chat, Document, File, InlineKeyboardMarkup, Message, Update, User)

from studbaza import client_bot as cb, common, store as s, texts as t
from studbaza.config import Config

UID = 10


class FakeTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls, self.blocked = [], False

    async def close(self): pass

    async def stream_content(self, *a, **k):
        yield b"content"

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if self.blocked and name == "SendMessage" and method.chat_id == UID:
            raise TelegramForbiddenError(method, "bot was blocked")
        self.calls.append((name, method))
        if name == "GetFile":
            return File(file_id="f", file_unique_id="f", file_path="x")
        if name == "AnswerCallbackQuery":
            return True
        return Message(message_id=1, date=datetime.now(), chat=Chat(id=UID, type="private"), text="ok")


class Client:
    def __init__(self, tmp_path, lilbro=None):
        self.tg = FakeTelegram()
        self.bot = Bot("1:test", session=self.tg)
        self.store = s.Store(tmp_path)
        self.cfg = Config(tmp_path, payment_details="РЕКВИЗИТЫ")
        self.dp = cb.build_dispatcher(self.store, self.cfg, lilbro)
        self.user = User(id=UID, is_bot=False, first_name="Клиент")
        self.n = 0

    async def feed(self, **kw):
        self.n += 1
        await self.dp.feed_update(self.bot, Update(update_id=self.n, **kw))

    def msg(self, **kw):
        return Message(message_id=self.n + 1, date=datetime.now(), chat=Chat(id=UID, type="private"),
                       from_user=self.user, **kw)

    async def say(self, text): await self.feed(message=self.msg(text=text))

    async def send_file(self, size=5):
        await self.feed(message=self.msg(document=Document(
            file_id="f", file_unique_id="f", file_name="чек.pdf", file_size=size)))

    async def tap(self, data):
        await self.feed(callback_query=CallbackQuery(
            id="1", from_user=self.user, chat_instance="1", data=data, message=self.msg(text="кнопки")))

    async def flush(self): await cb.flush_outbox(self.bot, self.store)

    def staff_kinds(self): return [r["kind"] for r in self.store.outbox_due("staff", 99)]

    def last(self, chat=UID):
        return [m for n, m in self.tg.calls if n in ("SendMessage", "EditMessageText") and m.chat_id == chat][-1]

    def buttons(self):
        m = self.last().reply_markup
        return [b.callback_data for r in m.inline_keyboard for b in r] if isinstance(m, InlineKeyboardMarkup) else []


def test_full_path(tmp_path):
    async def go():
        c = Client(tmp_path)
        await c.say("/start site")
        await c.say(t.BTN_NEW)
        await c.tap("aud:0")
        await c.tap("srv:1")
        await c.say("Логотип <b> & ко")
        await c.say("вчера")
        assert "Не понял" in c.last().text
        await c.say((date.today() + timedelta(days=9)).strftime("%d.%m.%Y"))
        await c.send_file(common.MAX_FILE + 1)
        assert "20 МБ" in c.last().text
        await asyncio.gather(c.send_file(), c.send_file())  # альбом
        await c.tap("files_done")
        await c.tap("send")
        i = int(re.search(r"№(\d+)", c.last().text)[1])
        assert c.store.order(i)["source"] == "site"
        await c.flush()
        assert c.staff_kinds() == ["new_order"]
        assert len(c.store.order_files(i, "task")) == 2

        c.store.set_price(i, 1, 200_000, 60)
        await c.flush()
        assert "100 000 сум" in c.last().text and f"pay:{i}" in c.buttons()
        await c.tap(f"pay:{i}")
        assert "РЕКВИЗИТЫ" in c.last().text
        await c.say("оплатил")
        assert "Жду чек" in c.last().text
        await c.send_file()
        assert c.store.order(i)["status"] == s.PREPAY_CHECK
        c.store.confirm_payment(1, 1)
        c.store.take_order(i, 5)
        await c.flush()

        await c.tap(f"msg:{i}")
        await c.say("Привет")
        await c.flush()
        assert c.staff_kinds()[-1] == "client_message"
        c.store.submit_work(i, 5, [c.store.save_bytes("work.zip", b"w")])
        c.store.approve_work(i, 1, c.store.save_bytes("p.png", b"p"))
        await c.flush()
        assert {f"pay:{i}", f"rev:{i}"} <= set(c.buttons())
        await c.tap(f"pay:{i}")
        await c.send_file()
        c.store.confirm_payment(2, 1)
        await c.flush()
        docs = [m.document.filename for n, m in c.tg.calls if n == "SendDocument" and m.chat_id == UID]
        assert docs == ["p.png", "work.zip"]

        c.store.db.execute("UPDATE orders SET delivered_at=1")
        c.store.close_expired()
        await c.flush()
        await c.tap(f"rate:{i}:5")
        await c.say("Отлично")
        await c.tap(f"pub:{i}:1")
        r = c.store._one("SELECT * FROM reviews")
        assert (r["rating"], r["text"], r["may_publish"]) == (5, "Отлично", 1)
        assert not c.store.outbox_due("client")
    asyncio.run(go())


def test_menu_interrupts_and_foreign_order_hidden(tmp_path):
    async def go():
        c = Client(tmp_path)
        await c.say("/start")
        await c.say(t.BTN_HELP)
        await c.say(t.BTN_RULES)
        assert c.last().text == t.RULES
        c.store.upsert_client(77, "Другой")
        i = c.store.start_draft(77)
        c.store.submit_order(i, 77, "Студент", "Дизайн", "секрет", "01.01.2030")
        await c.tap(f"order:{i}")
        assert c.tg.calls[-1][1].text == "Заказ не найден."
    asyncio.run(go())


def test_blocked_client_reported_to_admins(tmp_path):
    async def go():
        c = Client(tmp_path)
        c.store.upsert_client(UID, "Клиент")
        i = c.store.start_draft(UID)
        c.store.submit_order(i, UID, "Студент", "Дизайн", "x", "01.01.2030")
        c.store.set_price(i, 1, 100, 60)
        c.tg.blocked = True
        await c.flush()
        assert c.staff_kinds()[-1] == "not_reached"
    asyncio.run(go())


def test_deadline():
    today = date(2026, 12, 24)
    assert cb.parse_deadline("25.01", today) == date(2027, 1, 25)
    assert cb.parse_deadline("24.12.2026", today) == today
    for bad in ("23.12.2026", "31.02.2027", "завтра", "1.2.3.4", ""):
        assert cb.parse_deadline(bad, today) is None
