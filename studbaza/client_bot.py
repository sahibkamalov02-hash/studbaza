"""Бот 1, клиентский. Запуск: python -m studbaza.client_bot"""
import asyncio
import logging
from contextlib import suppress
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart, ExceptionTypeFilter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup

from . import config, store as s, texts as t
from .config import TASHKENT
from .common import MAX_TEXT, attachment, every, flush, kb, on_order_error, read_text, store_file
from .lilbro import Lilbro, Unavailable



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


router = Router()
router.message.filter(F.chat.type == "private")
# --- меню: работает из любого места и прерывает текущий шаг ---

@router.message(CommandStart())
async def start(message: Message, command: CommandObject, state: FSMContext, store: s.Store, lilbro: Lilbro | None):
    await state.clear()
    user = message.from_user
    store.upsert_client(user.id, user.full_name, user.username)
    if (command.args or "").startswith("w_"):  # заявка, заполненная на сайте
        order_id, lead = store.claim_lead(command.args[2:], user.id)
        await message.answer(f"Продолжим заявку с сайта.\n\nУслуга: {lead['service']}\nСрок: {lead['deadline']}",
                             reply_markup=MENU)
        await state.set_data({"order_id": order_id, **{k: lead[k] for k in s.LEAD_FIELDS}})
        return await ask_files(message, state)
    # ссылка с сайта: https://t.me/ИМЯ_БОТА?start=site
    await state.set_data({"source": "site" if command.args == "site" else "telegram"})
    await message.answer(t.WELCOME, reply_markup=MENU)
    if lilbro:
        await message.answer(t.LILBRO_HELLO)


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
    await ask_files(message, state)


async def ask_files(message: Message, state: FSMContext):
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


# --- Lilbro: отвечает, только когда клиент не заполняет другой шаг ---

@router.message(StateFilter(None), F.text)
async def ask_lilbro(message: Message, state: FSMContext, store: s.Store, bot: Bot, lilbro: Lilbro | None):
    if not lilbro:
        return await fallback(message)
    if not (text := await read_text(message)):
        return
    user = message.from_user
    async with lilbro.locks[user.id]:
        if store.lilbro_used(user.id) >= lilbro.daily_limit:
            return await message.answer(t.LILBRO_LIMIT, reply_markup=MENU)
        store.upsert_client(user.id, user.full_name, user.username)
        store.lilbro_add(user.id, "user", text)
        with suppress(TelegramAPIError):
            await bot.send_chat_action(user.id, "typing")
        today = datetime.now(TASHKENT).date()
        try:
            reply = await lilbro.ask(store.lilbro_history(user.id), store.client_orders(user.id), today)
        except Unavailable:
            return await message.answer(t.LILBRO_DOWN, reply_markup=MENU)

        said, draft = [reply.text] if reply.text else [], None
        if reply.human is not None:
            store.call_human(user.id, f"{text}\n\nLilbro: {reply.human[:900]}")
            said.append(t.LILBRO_HUMAN)
        elif reply.order:
            date = parse_deadline(reply.order["deadline"], today)
            if not date:
                said.append("К какому числу нужна работа? Напишите дату, например 25.01.2027")
            elif await state.get_state() is None:  # пока ждали ответ, клиент мог нажать другую кнопку
                draft = {**reply.order, "deadline": date.strftime("%d.%m.%Y"),
                         "description": reply.order["description"][:MAX_TEXT]}
                said.append(t.LILBRO_ORDER)
            else:
                said.append("Закончите текущий шаг и напишите мне снова, тогда оформим заявку.")
        store.lilbro_add(user.id, "assistant", "\n\n".join(said))
        for part in said:
            await message.answer(part)
        if draft:
            source = (await state.get_data()).get("source", "telegram")
            await state.set_data({**draft, "order_id": store.start_draft(user.id, source)})
            await ask_files(message, state)


@router.message()
async def fallback(message: Message):
    await message.answer("Выберите действие в меню ниже.", reply_markup=MENU)


# --- отправка уведомлений ---

async def flush_outbox(bot, store):
    def render(item, data):
        order = store.order(item["order_id"]) if item["order_id"] else None
        if item["kind"] == "ask_review":
            markup = kb([(f"{n}⭐", f"rate:{order['id']}:{n}") for n in range(1, 6)])
        elif item["kind"] == "message":
            markup = kb([("Ответить", f"msg:{order['id']}")])
        else:
            markup = order_kb(order) if order else None
        return item["client_id"], t.client_notice(item["kind"], order, data), markup

    await flush(bot, store, "client", render)


def build_dispatcher(store, cfg, lilbro=None):
    dp = Dispatcher(store=store, cfg=cfg, lilbro=lilbro)
    router._parent_router = None  # позволяет собрать диспетчер повторно (в тестах)
    dp.include_router(router)
    dp.errors.register(on_order_error, ExceptionTypeFilter(s.OrderError))
    return dp


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if not cfg.client_token or not cfg.payment_details:
        raise SystemExit("Заполните CLIENT_BOT_TOKEN и PAYMENT_DETAILS в файле .env")
    store = s.Store(cfg.data_dir)
    bot = Bot(cfg.client_token)
    lilbro = Lilbro(cfg.anthropic_key, cfg.lilbro_model, cfg.lilbro_daily_limit) if cfg.anthropic_key else None
    if not lilbro:
        logging.info("ANTHROPIC_API_KEY не задан, бот работает без Lilbro")

    async def job():
        store.close_expired()
        store.remind_payments()
        store.report_lost_leads()
        await flush_outbox(bot, store)

    task = asyncio.create_task(every(2, job))
    try:
        await build_dispatcher(store, cfg, lilbro).start_polling(bot)
    finally:
        task.cancel()
        store.close()


if __name__ == "__main__":
    asyncio.run(main())
