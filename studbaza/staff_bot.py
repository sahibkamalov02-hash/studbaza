"""Бот 2, рабочий: для авторов и админов. Запуск: python -m studbaza.staff_bot"""
import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart, ExceptionTypeFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup

from . import config, store as s, texts as t
from .common import attachment, every, flush, kb, on_order_error, read_text, send_files, store_file

MAX_PRICE = 10 ** 10


class Ask(StatesGroup):
    apply = State()
    price = State()        # data: id
    fee = State()          # data: id, price
    admin_text = State()   # data: action, id
    preview = State()      # data: id
    author_text = State()  # data: id
    work = State()         # data: id


async def is_admin(event, store: s.Store):
    """Права даёт роль в базе, а не участие в чате."""
    return store.is_staff(event.from_user.id, s.ADMIN, s.OWNER)


async def is_member(event, store: s.Store):
    return store.is_staff(event.from_user.id)


common_router, admin_router, author_router, last_router = Router(), Router(), Router(), Router()
ROUTERS = (common_router, admin_router, author_router, last_router)
for _r in ROUTERS[1:]:
    _r.message.filter(F.chat.type == "private")
admin_router.message.filter(is_admin)
admin_router.callback_query.filter(is_admin)
author_router.message.filter(is_member)
author_router.callback_query.filter(is_member)


def menu(admin):
    rows = [[KeyboardButton(text=t.BTN_FREE), KeyboardButton(text=t.BTN_MY)]]
    if admin:
        rows.append([KeyboardButton(text=t.BTN_ALL), KeyboardButton(text=t.BTN_TEAM)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


# --- кнопки ---

def payment_kb(pid):
    return kb([("✅ Деньги пришли", f"paid:{pid}"), ("❌ Отклонить", f"ask:reject:{pid}")])


def admin_kb(o, payment):
    i, st = o["id"], o["status"]
    rows = []
    if st in (s.NEW, s.WAIT_PREPAY):
        rows.append([("💰 Назвать цену", f"price:{i}"), ("Отказать", f"ask:decline:{i}")])
    if payment:
        rows += [[("✅ Деньги пришли", f"paid:{payment['id']}"), ("❌ Отклонить", f"ask:reject:{payment['id']}")]]
    if st == s.WORK_CHECK:
        rows.append([("✅ Принять", f"approve:{i}"), ("↩️ Вернуть", f"ask:return:{i}")])
    if st in s.CHAT_STATUSES:
        rows.append([("💬 Клиенту", f"ask:say:{i}")])
    if st in (s.IN_PROGRESS, s.REVISION):
        rows.append([("Снять автора", f"release:{i}")])
    if st in (s.OPEN, s.IN_PROGRESS, s.WORK_CHECK, s.WAIT_FINAL, s.DELIVERED, s.REVISION):
        rows.append([("Отменить с возвратом", f"ask:refund:{i}")])
    rows.append([("📎 Файлы", f"files:{i}"), ("🕘 Переписка", f"hist:{i}")])
    return kb(*rows)


def author_kb(o):
    i, st, rows = o["id"], o["status"], []
    if st in (s.IN_PROGRESS, s.REVISION):
        rows.append([("📤 Сдать работу", f"work:{i}")])
    if st in s.CHAT_STATUSES:
        rows.append([("💬 Клиенту", f"write:{i}")])
    rows.append([("📎 Файлы", f"myfiles:{i}"), ("🕘 Переписка", f"myhist:{i}")])
    return kb(*rows)


def open_kb(i):
    return kb([("✋ Взять заказ", f"take:{i}"), ("📎 Файлы задания", f"task:{i}")])


# --- помощники ---

def arg(call):
    return int(call.data.split(":")[-1])


async def private_step(call: CallbackQuery, bot: Bot, fsm_storage, state, text, **data):
    """Продолжает разговор в личке: в общем чате бот не видит обычные сообщения."""
    uid = call.from_user.id
    try:
        await bot.send_message(uid, text)
    except TelegramAPIError:
        return await call.answer("Сначала откройте личный чат со мной и нажмите /start.", show_alert=True)
    ctx = FSMContext(storage=fsm_storage, key=StorageKey(bot_id=bot.id, chat_id=uid, user_id=uid))
    await ctx.set_state(state)
    await ctx.set_data(data)
    await call.answer("Жду вас в личном чате" if call.message and call.message.chat.id != uid else None)


async def done(call: CallbackQuery, bot: Bot, text):
    """Убирает кнопки и пишет в тот же чат, кто что сделал."""
    await call.answer("Готово")
    if call.message:
        chat, mid = call.message.chat.id, call.message.message_id
        with suppress(TelegramAPIError):
            await bot.edit_message_reply_markup(chat_id=chat, message_id=mid, reply_markup=None)
        with suppress(TelegramAPIError):
            await bot.send_message(chat, f"{text}\n{call.from_user.full_name}")


async def orders_list(message, title, orders, prefix):
    if not orders:
        return await message.answer("Таких заказов сейчас нет.")
    await message.answer(title, reply_markup=kb(
        *[[(f"№{o['id']} · до {o['deadline']} · {t.STATUS[o['status']]}", f"{prefix}:{o['id']}")] for o in orders]))


async def send_history(bot, uid, store, order_id):
    names = {"client": "Клиент", "author": "Автор", "admin": "Админ"}
    rows = store.history(order_id)
    if not rows:
        await bot.send_message(uid, f"По заказу №{order_id} переписки пока нет.")
    for m in rows:
        await bot.send_message(uid, f"№{order_id}, {names[m['sender']]}:\n{m['text']}")


# --- для всех ---

@common_router.message(Command("id"))
@common_router.channel_post(Command("id"))
async def show_id(message: Message):
    await message.answer(f"ID этого чата: {message.chat.id}")


@common_router.message(CommandStart(), F.chat.type == "private")
async def start(message: Message, state: FSMContext, store: s.Store):
    await state.clear()
    user = message.from_user
    row = store.staff(user.id)
    if row is None or row["status"] == "rejected":
        await state.set_state(Ask.apply)
        await message.answer(t.APPLY)
    elif row["status"] == "pending":
        await message.answer("Анкета на рассмотрении. Напишу, когда администратор ответит.")
    elif row["status"] == "blocked":
        await message.answer("Доступ закрыт. Вопросы к администратору.")
    else:
        store.update_staff_name(user.id, user.full_name, user.username)
        await message.answer(t.STAFF_WELCOME, reply_markup=menu(row["role"] != s.AUTHOR))


@common_router.message(Command("cancel"), F.chat.type == "private")
async def cancel_step(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Хорошо, остановились.")


@common_router.message(Ask.apply, F.chat.type == "private")
async def apply(message: Message, state: FSMContext, store: s.Store):
    if text := await read_text(message):
        await state.clear()
        store.apply(message.from_user.id, message.from_user.full_name, message.from_user.username, text)
        await message.answer("Анкета отправлена. Напишу, когда администратор ответит.")


# --- меню: выше шагов, поэтому прерывает их ---

@admin_router.message(F.text == t.BTN_ALL)
async def all_orders(message: Message, state: FSMContext, store: s.Store):
    await state.clear()
    await orders_list(message, "Активные заказы:", store.active_orders(), "order")


@admin_router.message(F.text == t.BTN_TEAM)
async def team(message: Message, state: FSMContext, store: s.Store):
    await state.clear()
    await message.answer("Команда:", reply_markup=kb(
        *[[(f"{p['name']}: {t.ROLES[p['role']]}{t.STAFF_STATUS[p['status']]}", f"member:{p['id']}")]
          for p in store.team()[:90]]))


@author_router.message(F.text == t.BTN_FREE)
async def free_orders(message: Message, state: FSMContext, store: s.Store):
    await state.clear()
    await orders_list(message, "Свободные заказы:", store.open_orders(), "free")


@author_router.message(F.text == t.BTN_MY)
async def my_orders(message: Message, state: FSMContext, store: s.Store):
    await state.clear()
    await orders_list(message, "Ваши заказы:", store.author_orders(message.from_user.id), "mine")


# --- админ: заказы ---

@admin_router.callback_query(F.data.startswith("order:"))
async def order_card(call: CallbackQuery, bot: Bot, store: s.Store):
    o = store.order(arg(call))
    await call.answer()
    text = f"{t.order_card(o)}\n\nКлиент: {t.person(store.client(o['client_id']))}"
    if o["author_fee"]:
        text += f"\nОплата автора: {t.money(o['author_fee'])}"
    if author := store.staff(o["author_id"]):
        text += f"\nАвтор: {t.person(author)}"
    await bot.send_message(call.from_user.id, text, reply_markup=admin_kb(o, store.pending_payment(o["id"])))


def parse_money(text):
    digits = text.replace(" ", "").replace("\u00a0", "")
    if not (digits.isascii() and digits.isdigit() and len(digits) <= 11 and 2 <= int(digits) <= MAX_PRICE):
        raise ValueError("Напишите сумму одним числом, например 200000")
    return int(digits)


def text_action(method, reply):
    def run(store, i, uid, text):
        getattr(store, method)(i, uid, text)
        return reply
    return run


# действие: (вопрос, что сделать с ответом)
ACTIONS = {
    "decline": ("Почему отказываем по заявке №{}? Причину увидит клиент.", text_action("decline", "Клиенту отправлен отказ.")),
    "reject": ("Почему отклоняем платёж №{}? Причину увидит клиент.", text_action("reject_payment", "Платёж отклонён.")),
    "return": ("Что исправить в заказе №{}? Это увидит автор.", text_action("return_work", "Работа возвращена автору.")),
    "refund": ("Заказ №{} будет отменён, деньги вы возвращаете сами. Напишите причину, её увидит клиент. "
               "Передумали: /cancel", text_action("refund", "Заказ отменён. Не забудьте вернуть деньги.")),
    "say": ("Сообщение клиенту по заказу №{}:",
            lambda store, i, uid, text: store.message_to_client(i, "admin", uid, text) or "Отправлено клиенту."),
    "answer": ("Ответ клиенту (id {}):", text_action("answer_client", "Отправлено клиенту.")),
}


@admin_router.callback_query(F.data.startswith("price:"))
async def ask_price(call: CallbackQuery, bot: Bot, fsm_storage):
    await private_step(call, bot, fsm_storage, Ask.price,
                       f"Заказ №{arg(call)}. Сколько заплатит клиент? Сумма в сумах, одним числом:", id=arg(call))


@admin_router.message(Ask.price)
async def got_price(message: Message, state: FSMContext):
    try:
        price = parse_money(message.text or "")
    except ValueError as e:
        return await message.answer(str(e))
    await state.update_data(price=price)
    await state.set_state(Ask.fee)
    await message.answer(f"Цена для клиента: {t.money(price)}. Сколько из них получит автор?")


@admin_router.message(Ask.fee)
async def got_fee(message: Message, state: FSMContext, store: s.Store):
    d = await state.get_data()
    try:
        fee = parse_money(message.text or "")
        if fee > d["price"]:
            raise ValueError(f"Это больше цены заказа ({t.money(d['price'])}). Напишите сумму ещё раз.")
    except ValueError as e:  # опечатка: ждём ответ ещё раз
        return await message.answer(str(e))
    await state.clear()
    store.set_price(d["id"], message.from_user.id, d["price"], fee)
    await message.answer(f"Заказ №{d['id']}: цена отправлена клиенту.\n\nКлиент платит: {t.money(d['price'])}, "
                         f"из них предоплата {t.money(s.prepay_amount(d['price']))}\nАвтор получит: {t.money(fee)}\n"
                         f"Остаётся вам: {t.money(d['price'] - fee)}\n\n"
                         "Ошиблись? До оплаты цену можно назвать заново.")


@admin_router.callback_query(F.data.startswith("ask:"))
async def ask_text(call: CallbackQuery, bot: Bot, fsm_storage):
    action = call.data.split(":")[1]
    await private_step(call, bot, fsm_storage, Ask.admin_text, ACTIONS[action][0].format(arg(call)),
                       action=action, id=arg(call))


@admin_router.message(Ask.admin_text)
async def got_text(message: Message, state: FSMContext, store: s.Store):
    if not (text := await read_text(message)):
        return
    d = await state.get_data()
    await state.clear()
    await message.answer(ACTIONS[d["action"]][1](store, d["id"], message.from_user.id, text))


@admin_router.callback_query(F.data.startswith("paid:"))
async def paid_ask(call: CallbackQuery, bot: Bot, store: s.Store):
    p = store.payment(arg(call))
    if not p or p["status"] != "pending":
        raise s.OrderError("Платёж уже проверен.")
    await call.answer()
    await bot.send_message(call.message.chat.id,
                           f"Заказ №{p['order_id']}: {t.money(p['amount'])} точно на счёте? Отменить подтверждение нельзя.",
                           reply_markup=kb([("Да, деньги на счёте", f"paid_yes:{p['id']}")]))


@admin_router.callback_query(F.data.startswith("paid_yes:"))
async def paid_yes(call: CallbackQuery, bot: Bot, store: s.Store):
    store.confirm_payment(arg(call), call.from_user.id)
    await done(call, bot, f"✅ Платёж №{arg(call)} подтверждён.")


@admin_router.callback_query(F.data.startswith("approve:"))
async def approve(call: CallbackQuery, bot: Bot, store: s.Store, fsm_storage):
    i = arg(call)
    if store.needs_preview(i):
        return await private_step(call, bot, fsm_storage, Ask.preview,
                                  f"Заказ №{i}: пришлите пример для клиента, часть работы с водяным знаком. "
                                  "Одним файлом или фото.", id=i)
    store.approve_work(i, call.from_user.id)
    await done(call, bot, f"✅ Доработка по заказу №{i} отправлена клиенту.")


@admin_router.message(Ask.preview)
async def got_preview(message: Message, state: FSMContext, store: s.Store, bot: Bot):
    if not attachment(message):
        return await message.answer("Жду файл или фото. Передумали? Команда /cancel.")
    i = (await state.get_data())["id"]
    await store_file(message, bot, store, lambda f: store.approve_work(i, message.from_user.id, f))
    await state.clear()
    await message.answer(f"Работа №{i} принята, пример отправлен клиенту.")


@admin_router.callback_query(F.data.startswith("release:"))
async def release(call: CallbackQuery, bot: Bot, store: s.Store):
    store.release(arg(call), call.from_user.id)
    await done(call, bot, f"Автор снят с заказа №{arg(call)}, заказ снова свободен.")


@admin_router.callback_query(F.data.startswith("files:"))
async def admin_files(call: CallbackQuery, bot: Bot, store: s.Store):
    o = store.order(arg(call))
    ids = [f for kind in ("task", "message", "receipt") for f in store.order_files(o["id"], kind)]
    if o["version"]:
        ids += store.order_files(o["id"], "result", o["version"])
    await call.answer(None if ids else "Файлов нет.")
    await send_files(bot, store, call.from_user.id, ids)


@admin_router.callback_query(F.data.startswith("hist:"))
async def admin_history(call: CallbackQuery, bot: Bot, store: s.Store):
    await call.answer()
    await send_history(bot, call.from_user.id, store, arg(call))


# --- админ: команда ---

@admin_router.callback_query(F.data.startswith("member:"))
async def member(call: CallbackQuery, bot: Bot, store: s.Store):
    p = store.staff(arg(call))
    if not p:
        raise s.OrderError("Человек не найден.")
    i, rows, me = p["id"], [], store.staff(call.from_user.id)
    if p["status"] == "pending":
        rows.append([("✅ Принять", f"app_yes:{i}"), ("❌ Отказать", f"app_no:{i}")])
    elif p["role"] != s.OWNER and (me["role"] == s.OWNER or p["role"] == s.AUTHOR):
        if me["role"] == s.OWNER:
            rows.append([("Сделать админом", f"role:admin:{i}")] if p["role"] == s.AUTHOR
                        else [("Сделать автором", f"role:author:{i}")])
        rows.append([("Закрыть доступ", f"access:blocked:{i}")] if p["status"] == "active"
                    else [("Открыть доступ", f"access:active:{i}")])
    await call.answer()
    text = f"{t.person(p)}\n{t.ROLES[p['role']]}{t.STAFF_STATUS[p['status']]}\n\n{p['about'] or ''}"
    await bot.send_message(call.from_user.id, text, reply_markup=kb(*rows) if rows else None)


@admin_router.callback_query(F.data.startswith("app_yes:") | F.data.startswith("app_no:"))
async def application(call: CallbackQuery, bot: Bot, store: s.Store):
    accept = call.data.startswith("app_yes")
    store.decide_application(arg(call), accept)
    await done(call, bot, f"Анкета {t.person(store.staff(arg(call)))}: {'принята' if accept else 'отклонена'}.")


@admin_router.callback_query(F.data.startswith("role:") | F.data.startswith("access:"))
async def change_member(call: CallbackQuery, bot: Bot, store: s.Store):
    what, value, _ = call.data.split(":")
    store.change_staff(call.from_user.id, arg(call), **{"role" if what == "role" else "status": value})
    p = store.staff(arg(call))
    await done(call, bot, f"{t.person(p)}: {t.ROLES[p['role']]}{t.STAFF_STATUS[p['status']]}.")


# --- автор ---

def own_order(store, call):
    o = store.order(arg(call))
    if o["author_id"] != call.from_user.id:
        raise s.OrderError("Этот заказ ведёт другой автор.")
    return o


def free_order(store, call):
    o = store.order(arg(call))
    if o["status"] != s.OPEN:
        raise s.OrderError("Этот заказ уже взяли.")
    return o


@author_router.callback_query(F.data.startswith("free:"))
async def free_card(call: CallbackQuery, bot: Bot, store: s.Store):
    o = free_order(store, call)
    await call.answer()
    await bot.send_message(call.from_user.id, t.author_card(o), reply_markup=open_kb(o["id"]))


@author_router.callback_query(F.data.startswith("task:"))
async def task_files(call: CallbackQuery, bot: Bot, store: s.Store):
    ids = store.order_files(free_order(store, call)["id"], "task")
    await call.answer("Отправляю в личный чат" if ids else "Клиент не приложил файлов.")
    await send_files(bot, store, call.from_user.id, ids)


@author_router.callback_query(F.data.startswith("take:"))
async def take(call: CallbackQuery, bot: Bot, store: s.Store):
    free_order(store, call)
    store.take_order(arg(call), call.from_user.id)
    await done(call, bot, f"Заказ №{arg(call)} взят в работу.")


@author_router.callback_query(F.data.startswith("mine:"))
async def my_card(call: CallbackQuery, bot: Bot, store: s.Store):
    o = own_order(store, call)
    await call.answer()
    await bot.send_message(call.from_user.id, f"{t.author_card(o)}\n\nСтатус: {t.STATUS[o['status']]}",
                           reply_markup=author_kb(o))


@author_router.callback_query(F.data.startswith("myfiles:"))
async def my_files(call: CallbackQuery, bot: Bot, store: s.Store):
    i = own_order(store, call)["id"]
    ids = store.order_files(i, "task") + store.order_files(i, "message")
    await call.answer(None if ids else "Файлов нет.")
    await send_files(bot, store, call.from_user.id, ids)


@author_router.callback_query(F.data.startswith("myhist:"))
async def my_history(call: CallbackQuery, bot: Bot, store: s.Store):
    i = own_order(store, call)["id"]
    await call.answer()
    await send_history(bot, call.from_user.id, store, i)


@author_router.callback_query(F.data.startswith("write:"))
async def write_ask(call: CallbackQuery, bot: Bot, store: s.Store, fsm_storage):
    i = own_order(store, call)["id"]
    await private_step(call, bot, fsm_storage, Ask.author_text, f"Сообщение клиенту по заказу №{i} (только текст):", id=i)


@author_router.message(Ask.author_text)
async def write_send(message: Message, state: FSMContext, store: s.Store):
    if attachment(message):  # иначе готовую работу можно отдать в обход оплаты
        return await message.answer("Файлы клиенту не передаю. Готовую работу сдавайте кнопкой «Сдать работу».")
    if text := await read_text(message):
        i = (await state.get_data())["id"]
        await state.clear()
        store.message_to_client(i, "author", message.from_user.id, text)
        await message.answer("Отправлено клиенту.")


SEND_WORK = kb([("✅ Сдать на проверку", "work_send")])


@author_router.callback_query(F.data.startswith("work:"))
async def work_ask(call: CallbackQuery, bot: Bot, store: s.Store, fsm_storage):
    store.start_work_upload(arg(call), call.from_user.id)
    await private_step(call, bot, fsm_storage, Ask.work,
                       f"Заказ №{arg(call)}: пришлите файлы работы (до {s.MAX_ORDER_FILES}, каждый до 20 МБ), "
                       "потом нажмите «Сдать на проверку».", id=arg(call))


@author_router.message(Ask.work)
async def work_file(message: Message, state: FSMContext, store: s.Store, bot: Bot):
    if not attachment(message):
        return await message.answer("Жду файл. Передумали? Команда /cancel.")
    i = (await state.get_data())["id"]
    count = await store_file(message, bot, store, lambda f: store.add_work_file(i, message.from_user.id, f))
    await message.answer(f"Файл принят. Всего: {count}", reply_markup=SEND_WORK)


@author_router.callback_query(Ask.work, F.data == "work_send")
async def work_send(call: CallbackQuery, state: FSMContext, store: s.Store, bot: Bot):
    i = (await state.get_data())["id"]
    store.submit_work(i, call.from_user.id)
    await state.clear()
    await done(call, bot, f"Работа по заказу №{i} отправлена на проверку.")


# --- остальное ---

@last_router.callback_query()
async def no_access(call: CallbackQuery):
    await call.answer("Нет доступа или кнопка уже не работает.", show_alert=True)


@last_router.message()
async def fallback(message: Message):
    await message.answer("Нажмите /start, чтобы открыть меню.")


# --- уведомления ---

def render_notice(store, cfg, item, data):
    kind, to = item["kind"], data.get("to")
    o = store.order(item["order_id"]) if item["order_id"] else None
    client = store.client(o["client_id"] if o else item["client_id"])
    member_id = data.get("staff_id") or (o["author_id"] if o else None)
    text = t.staff_notice(kind, o, client, data, store.staff(member_id))
    markup = None
    if kind == "new_order":
        markup = kb([("💰 Назвать цену", f"price:{o['id']}"), ("Отказать", f"ask:decline:{o['id']}")])
    elif kind == "receipt":
        markup = payment_kb(data["payment_id"])
    elif kind == "order_open":
        markup = open_kb(o["id"])
    elif kind == "work_submitted":
        markup = kb([("✅ Принять", f"approve:{o['id']}"), ("↩️ Вернуть", f"ask:return:{o['id']}")])
    elif kind == "help":
        markup = kb([("Ответить", f"ask:answer:{client['id']}")])
    elif kind == "application":
        markup = kb([("✅ Принять", f"app_yes:{member_id}"), ("❌ Отказать", f"app_no:{member_id}")])

    if to is not None and (store.is_staff(to) or kind in ("app_rejected", "released", "stopped")):
        if kind in ("assigned", "revision", "work_returned", "client_message"):
            markup = author_kb(o)
        return to, text, markup
    if kind == "order_open" and cfg.team_channel_id:
        return cfg.team_channel_id, text, markup
    if to is not None:  # автору закрыли доступ: заказом занимается админ
        text += "\n\n⚠️ У автора нет доступа к боту. Откройте заказ и снимите автора."
        markup = kb([("Открыть заказ", f"order:{o['id']}")]) if o else None
    return cfg.admin_chat_id, text, markup


async def flush_outbox(bot, store, cfg):
    await flush(bot, store, "staff", lambda item, data: render_notice(store, cfg, item, data))


def build_dispatcher(store, cfg):
    dp = Dispatcher(store=store, cfg=cfg)
    for r in ROUTERS:
        r._parent_router = None  # позволяет собрать диспетчер повторно (в тестах)
        dp.include_router(r)
    dp.errors.register(on_order_error, ExceptionTypeFilter(s.OrderError))
    return dp


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if not cfg.staff_token:
        raise SystemExit("Заполните STAFF_BOT_TOKEN в файле .env")
    store = s.Store(cfg.data_dir)
    bot = Bot(cfg.staff_token)
    if cfg.owner_id:
        store.ensure_owner(cfg.owner_id)
    ready = cfg.owner_id and cfg.admin_chat_id
    if not ready:
        logging.warning("OWNER_ID или ADMIN_CHAT_ID не заданы: пока работает только /id, уведомления ждут в базе")
    task = asyncio.create_task(every(2, lambda: flush_outbox(bot, store, cfg))) if ready else None
    try:
        await build_dispatcher(store, cfg).start_polling(bot)
    finally:
        if task:
            task.cancel()
        store.close()


if __name__ == "__main__":
    asyncio.run(main())
