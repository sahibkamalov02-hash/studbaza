"""Бот 1, клиентский. Запуск: python -m studbaza.client_bot"""
import asyncio
import io
import json
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import (TelegramAPIError, TelegramForbiddenError, TelegramNetworkError,
                                TelegramRetryAfter)
from aiogram.filters import Command, CommandObject, CommandStart, ExceptionTypeFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, ErrorEvent, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup)

from . import config, store as s, texts as t

log = logging.getLogger("client_bot")
MAX_FILE = 20 * 1024 * 1024  # больше Telegram не даёт скачать боту
MAX_TEXT = 3000
TASHKENT = timezone(timedelta(hours=5))


class Form(StatesGroup):
    audience = State()
    service = State()
    description = State()
    deadline = State()
    files = State()
    confirm = State()


class Ask(StatesGroup):
    receipt = State()
    message = State()
    revision = State()
    help = State()
    review = State()


MENU = ReplyKeyboardMarkup(resize_keyboard=True, keyboard=[
    [KeyboardButton(text=t.BTN_NEW), KeyboardButton(text=t.BTN_ORDERS)],
    [KeyboardButton(text=t.BTN_RULES), KeyboardButton(text=t.BTN_HELP)]])


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows if row])


def order_kb(o):
    i, st, rows = o["id"], o["status"], []
    if st in (s.WAIT_PREPAY, s.WAIT_FINAL):
        rows.append([("💳 Оплатить", f"pay:{i}")])
    if st in (s.WAIT_FINAL, s.DELIVERED):
        rows.append([("✏️ Нужны правки", f"rev:{i}")])
    if st in s.CHAT_STATUSES:
        rows.append([("💬 Написать автору", f"msg:{i}")])
    if st in (s.NEW, s.WAIT_PREPAY):
        rows.append([("Отменить заявку", f"cancel:{i}")])
    return kb(*rows) if rows else None


def parse_deadline(text, today):
    """Принимает 25.01.2027 или 25.01 (ближайшая такая дата)."""
    parts = text.strip().split(".")
    try:
        if len(parts) == 2:
            day, month = map(int, parts)
            date = today.replace(year=today.year, month=month, day=day)
            if date < today:
                date = date.replace(year=today.year + 1)
        else:
            date = datetime.strptime(text.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None
    return date if date >= today else None


def attachment(message: Message):
    """(объект Telegram, имя файла) или None."""
    if message.document:
        return message.document, message.document.file_name or "file"
    if message.photo:
        return message.photo[-1], "photo.jpg"
    return None


async def fetch(message: Message, bot: Bot, store: s.Store):
    obj, name = attachment(message)
    if (obj.file_size or 0) > MAX_FILE:
        raise s.OrderError("Файл больше 20 МБ. Сожмите его или пришлите ссылку в описании.")
    buf = io.BytesIO()
    await bot.download(obj, destination=buf)
    return store.save_bytes(name, buf.getvalue())


async def store_file(message, bot, store, action):
    """Скачивает вложение и передаёт его в action. Если действие не прошло, файл удаляется."""
    file = await fetch(message, bot, store)
    try:
        return action(file)
    except BaseException:
        store.discard(file)
        raise


async def read_text(message: Message):
    text = (message.text or message.caption or "").strip()
    if not text:
        await message.answer("Напишите, пожалуйста, текстом.")
    elif len(text) > MAX_TEXT:
        await message.answer(f"Слишком длинно: не больше {MAX_TEXT} знаков. Остальное можно приложить файлом.")
    else:
        return text


router = Router()
router.message.filter(F.chat.type == "private")
group_router = Router()


@group_router.message(Command("id"))
async def chat_id(message: Message):
    await message.answer(f"ID этого чата: {message.chat.id}")


# --- меню: работает из любого места и прерывает текущий шаг ---

@router.message(CommandStart())
async def start(message: Message, command: CommandObject, state: FSMContext, store: s.Store):
    await state.clear()
    user = message.from_user
    store.upsert_client(user.id, user.full_name, user.username)
    # ссылка с сайта: https://t.me/ИМЯ_БОТА?start=site
    await state.set_data({"source": "site" if command.args == "site" else "telegram"})
    await message.answer(t.WELCOME, reply_markup=MENU)


@router.message(Command("cancel"))
async def cancel_step(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Хорошо, остановились.", reply_markup=MENU)


@router.message(F.text == t.BTN_RULES)
async def rules(message: Message, state: FSMContext):
    await state.set_state(None)
    await message.answer(t.RULES)


@router.message(F.text == t.BTN_ORDERS)
async def my_orders(message: Message, state: FSMContext, store: s.Store):
    await state.set_state(None)
    orders = store.client_orders(message.from_user.id)
    if not orders:
        return await message.answer("У вас пока нет заказов.")
    await message.answer("Ваши заказы:", reply_markup=kb(
        *[[(f"№{o['id']} · {t.STATUS[o['status']]}", f"order:{o['id']}")] for o in orders]))


@router.message(F.text == t.BTN_HELP)
async def ask_help(message: Message, state: FSMContext):
    await state.set_state(Ask.help)
    await message.answer("Опишите вопрос одним сообщением. Если он о заказе, укажите номер. Передадим администратору.")


@router.message(F.text == t.BTN_NEW)
async def new_order(message: Message, state: FSMContext, store: s.Store):
    user = message.from_user
    store.upsert_client(user.id, user.full_name, user.username)
    source = (await state.get_data()).get("source", "telegram")
    order_id = store.start_draft(user.id, source)
    await state.set_data({"order_id": order_id})
    await state.set_state(Form.audience)
    await message.answer("Кто вы? Остановиться можно командой /cancel.",
                         reply_markup=kb([(a, f"aud:{i}") for i, a in enumerate(t.AUDIENCES)]))


# --- анкета ---

@router.callback_query(Form.audience, F.data.startswith("aud:"))
async def form_audience(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(audience=t.AUDIENCES[int(call.data.split(":")[1])])
    await state.set_state(Form.service)
    await call.message.edit_text("Что нужно сделать?", reply_markup=kb(
        *[[(x, f"srv:{i}")] for i, x in enumerate(t.SERVICES)]))


@router.callback_query(Form.service, F.data.startswith("srv:"))
async def form_service(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(service=t.SERVICES[int(call.data.split(":")[1])])
    await state.set_state(Form.description)
    await call.message.edit_text("Опишите задачу: тема, объём, требования. Файлы приложим позже.")


@router.message(Form.description)
async def form_description(message: Message, state: FSMContext):
    if text := await read_text(message):
        await state.update_data(description=text)
        await state.set_state(Form.deadline)
        await message.answer("К какому числу? Например: 25.01.2027")


@router.message(Form.deadline)
async def form_deadline(message: Message, state: FSMContext):
    date = parse_deadline(message.text or "", datetime.now(TASHKENT).date())
    if not date:
        return await message.answer("Не понял дату. Напишите будущее число в виде 25.01.2027")
    await state.update_data(deadline=date.strftime("%d.%m.%Y"))
    await state.set_state(Form.files)
    await message.answer(f"Пришлите файлы к заданию (до {s.MAX_ORDER_FILES}, каждый до 20 МБ) или нажмите «Дальше».",
                         reply_markup=kb([("Дальше", "files_done")]))


@router.message(Form.files)
async def form_files(message: Message, state: FSMContext, store: s.Store, bot: Bot):
    if not attachment(message):
        return await message.answer("Пришлите документ или фото либо нажмите «Дальше».",
                                    reply_markup=kb([("Дальше", "files_done")]))
    order_id = (await state.get_data())["order_id"]
    count = await store_file(message, bot, store,
                             lambda f: store.add_task_file(order_id, message.from_user.id, f))
    await message.answer(f"Файл принят. Всего: {count}", reply_markup=kb([("Дальше", "files_done")]))


@router.callback_query(Form.files, F.data == "files_done")
async def form_check(call: CallbackQuery, state: FSMContext):
    await call.answer()
    d = await state.get_data()
    await state.set_state(Form.confirm)
    await call.message.answer(
        f"Проверьте заявку:\n\nКто: {d['audience']}\nУслуга: {d['service']}\nСрок: {d['deadline']}\n\n{d['description']}",
        reply_markup=kb([("✅ Отправить", "send"), ("Заполнить заново", "restart")]))


@router.callback_query(Form.confirm, F.data == "restart")
async def form_restart(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await call.message.edit_text(f"Нажмите «{t.BTN_NEW}», чтобы начать заново.")


@router.callback_query(Form.confirm, F.data == "send")
async def form_send(call: CallbackQuery, state: FSMContext, store: s.Store):
    d = await state.get_data()
    store.submit_order(d["order_id"], call.from_user.id, d["audience"], d["service"], d["description"], d["deadline"])
    await state.clear()
    await call.answer()
    await call.message.edit_text(f"Заявка №{d['order_id']} отправлена. Администратор проверит её и назовёт цену.")


# --- действия с заказом ---

def order_id_of(call):
    return int(call.data.split(":")[1])


@router.callback_query(F.data.startswith("order:"))
async def show_order(call: CallbackQuery, store: s.Store):
    order = store.order(order_id_of(call), call.from_user.id)
    await call.answer()
    await call.message.answer(t.order_card(order), reply_markup=order_kb(order))


@router.callback_query(F.data.startswith("cancel:"))
async def cancel_ask(call: CallbackQuery, store: s.Store):
    order = store.order(order_id_of(call), call.from_user.id)
    await call.answer()
    await call.message.answer(f"Отменить заявку №{order['id']}?",
                              reply_markup=kb([("Да, отменить", f"cancel_yes:{order['id']}")]))


@router.callback_query(F.data.startswith("cancel_yes:"))
async def cancel_do(call: CallbackQuery, store: s.Store):
    store.cancel(order_id_of(call), call.from_user.id)
    await call.answer()
    await call.message.edit_text(f"Заявка №{order_id_of(call)} отменена.")


@router.callback_query(F.data.startswith("pay:"))
async def pay(call: CallbackQuery, state: FSMContext, store: s.Store, cfg: config.Config):
    order = store.order(order_id_of(call), call.from_user.id)
    due = store.due(order)
    if not due:
        raise s.OrderError("Сейчас по этому заказу платить не нужно.")
    await state.set_state(Ask.receipt)
    await state.set_data({"order_id": order["id"]})
    await call.answer()
    await call.message.answer(
        f"Заказ №{order['id']}\nК оплате: {t.money(due[1])}\n\n{cfg.payment_details}\n\n"
        "После перевода пришлите сюда чек: фото или PDF.")


@router.message(Ask.receipt)
async def receipt(message: Message, state: FSMContext, store: s.Store, bot: Bot):
    if not attachment(message):
        return await message.answer("Жду чек: фото или PDF. Передумали? Команда /cancel.")
    order_id = (await state.get_data())["order_id"]
    await store_file(message, bot, store, lambda f: store.submit_receipt(order_id, message.from_user.id, f))
    await state.clear()
    await message.answer("Чек получен. Администратор сверит поступление денег, и я сразу напишу.")


@router.callback_query(F.data.startswith("rev:"))
async def revision_ask(call: CallbackQuery, state: FSMContext, store: s.Store):
    order = store.order(order_id_of(call), call.from_user.id)
    await state.set_state(Ask.revision)
    await state.set_data({"order_id": order["id"]})
    await call.answer()
    await call.message.answer(f"Что исправить в заказе №{order['id']}? Напишите всё одним сообщением.")


@router.message(Ask.revision)
async def revision(message: Message, state: FSMContext, store: s.Store):
    if text := await read_text(message):
        store.request_revision((await state.get_data())["order_id"], message.from_user.id, text)
        await state.clear()
        await message.answer("Правки переданы автору. Файл, если он нужен, пришлите через «Написать автору».")


@router.callback_query(F.data.startswith("msg:"))
async def message_ask(call: CallbackQuery, state: FSMContext, store: s.Store):
    order = store.order(order_id_of(call), call.from_user.id)
    await state.set_state(Ask.message)
    await state.set_data({"order_id": order["id"]})
    await call.answer()
    await call.message.answer(f"Напишите сообщение автору заказа №{order['id']}. Можно приложить один файл.")


@router.message(Ask.message)
async def message_send(message: Message, state: FSMContext, store: s.Store, bot: Bot):
    order_id, uid = (await state.get_data())["order_id"], message.from_user.id
    if attachment(message):
        await store_file(message, bot, store,
                         lambda f: store.message_from_client(order_id, uid, message.caption or "Файл", f))
    elif text := await read_text(message):
        store.message_from_client(order_id, uid, text)
    else:
        return
    await state.clear()
    await message.answer("Передал автору. Ответ придёт сюда.")


@router.message(Ask.help)
async def help_send(message: Message, state: FSMContext, store: s.Store):
    if text := await read_text(message):
        user = message.from_user
        store.upsert_client(user.id, user.full_name, user.username)
        store.call_human(user.id, text)
        await state.clear()
        await message.answer("Передал администратору. Ответим в ближайшее время.")


@router.callback_query(F.data.startswith("rate:"))
async def rate(call: CallbackQuery, state: FSMContext, store: s.Store):
    _, order_id, stars = call.data.split(":")
    store.rate(int(order_id), call.from_user.id, int(stars))
    await state.set_state(Ask.review)
    await state.set_data({"order_id": int(order_id)})
    await call.answer()
    await call.message.edit_text(f"Спасибо за оценку: {'⭐' * int(stars)}\n\nНапишите пару слов о работе или нажмите /cancel.")


@router.message(Ask.review)
async def review(message: Message, state: FSMContext, store: s.Store):
    if text := await read_text(message):
        order_id = (await state.get_data())["order_id"]
        store.review_text(order_id, message.from_user.id, text)
        await state.clear()
        await message.answer("Спасибо! Можно опубликовать отзыв без вашего имени?",
                             reply_markup=kb([("Да", f"pub:{order_id}:1"), ("Нет", f"pub:{order_id}:0")]))


@router.callback_query(F.data.startswith("pub:"))
async def publish(call: CallbackQuery, store: s.Store):
    _, order_id, allowed = call.data.split(":")
    store.review_consent(int(order_id), call.from_user.id, allowed == "1")
    await call.answer()
    await call.message.edit_text("Спасибо, учли!")


@router.callback_query()
async def stale_button(call: CallbackQuery):
    await call.answer("Эта кнопка уже не работает. Откройте «Мои заказы».", show_alert=True)


@router.message()
async def fallback(message: Message):
    await message.answer("Выберите действие в меню ниже.", reply_markup=MENU)


async def on_order_error(event: ErrorEvent):
    """Понятные отказы (OrderError) показываем человеку."""
    if event.update.callback_query:
        await event.update.callback_query.answer(str(event.exception)[:200], show_alert=True)
    elif event.update.message:
        await event.update.message.answer(str(event.exception))


# --- отправка уведомлений ---

async def send_item(bot, store, chat_id, item):
    order = store.order(item["order_id"]) if item["order_id"] else None
    data, markup = json.loads(item["data"]), None
    if item["target"] == "client":
        text = t.client_notice(item["kind"], order, data)
        if item["kind"] == "ask_review":
            markup = kb([(f"{n}⭐", f"rate:{order['id']}:{n}") for n in range(1, 6)])
        elif item["kind"] == "message":
            markup = kb([("Ответить", f"msg:{order['id']}")])
        else:
            markup = order_kb(order)
    else:
        client = store.client(order["client_id"] if order else item["client_id"])
        text = t.staff_notice(item["kind"], order, client, data)
    await bot.send_message(chat_id, text, reply_markup=markup)
    for file_id in json.loads(item["file_ids"]):
        row = store.file(file_id)
        await bot.send_document(chat_id, FSInputFile(store.file_path(row), filename=row["name"]))


async def flush_outbox(bot, store, cfg):
    items = store.outbox_due("client")
    if cfg.admin_chat_id:
        items += store.outbox_due("staff")
    for item in items:
        chat_id = item["client_id"] if item["target"] == "client" else cfg.admin_chat_id
        try:
            await send_item(bot, store, chat_id, item)
        except TelegramRetryAfter as e:
            store.outbox_retry(item["id"], e.retry_after, count=False)
        except TelegramNetworkError:
            store.outbox_retry(item["id"], 15, count=False)
        except (TelegramAPIError, OSError, KeyError) as e:
            log.warning("Уведомление %s не отправлено: %s", item["id"], e)
            if isinstance(e, TelegramForbiddenError) or item["attempts"] >= 4:
                store.outbox_failed(item, str(e))
            else:
                store.outbox_retry(item["id"], 30 * (item["attempts"] + 1))
        else:
            store.outbox_sent(item["id"])


async def background(bot, store, cfg):
    while True:
        try:
            store.close_expired()
            await flush_outbox(bot, store, cfg)
        except Exception:
            log.exception("Ошибка фоновой задачи")
        await asyncio.sleep(2)


def build_dispatcher(store, cfg):
    dp = Dispatcher(store=store, cfg=cfg)
    for r in (group_router, router):
        r._parent_router = None  # позволяет собрать диспетчер повторно (в тестах)
        dp.include_router(r)
    dp.errors.register(on_order_error, ExceptionTypeFilter(s.OrderError))
    return dp


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if not cfg.token or not cfg.payment_details:
        raise SystemExit("Заполните CLIENT_BOT_TOKEN и PAYMENT_DETAILS в файле .env")
    if not cfg.admin_chat_id:
        log.warning("ADMIN_CHAT_ID не задан: заявки сохраняются, но администраторы их не увидят")
    store = s.Store(cfg.data_dir)
    bot = Bot(cfg.token)
    task = asyncio.create_task(background(bot, store, cfg))
    try:
        await build_dispatcher(store, cfg).start_polling(bot)
    finally:
        task.cancel()
        store.close()


if __name__ == "__main__":
    asyncio.run(main())
