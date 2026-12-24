"""Общее для двух ботов: кнопки, приём файлов, доставка уведомлений."""
import asyncio
import io
import json
import logging

from aiogram.exceptions import (TelegramAPIError, TelegramForbiddenError, TelegramNetworkError,
                                TelegramRetryAfter)
from aiogram.types import ErrorEvent, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .store import OrderError

log = logging.getLogger("studbaza")
MAX_FILE = 20 * 1024 * 1024  # больше Telegram не даёт скачать боту
MAX_TEXT = 3000


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows if row])


def attachment(message: Message):
    """(объект Telegram, имя файла) или None."""
    if message.document:
        return message.document, message.document.file_name or "file"
    if message.photo:
        return message.photo[-1], "photo.jpg"
    return None


async def store_file(message, bot, store, action):
    """Скачивает вложение и передаёт его в action. Если действие не прошло, файл удаляется."""
    obj, name = attachment(message)
    if (obj.file_size or 0) > MAX_FILE:
        raise OrderError("Файл больше 20 МБ. Сожмите его или разделите на части.")
    buf = io.BytesIO()
    await bot.download(obj, destination=buf)
    file = store.save_bytes(name, buf.getvalue())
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
        await message.answer(f"Слишком длинно: не больше {MAX_TEXT} знаков.")
    else:
        return text


async def on_order_error(event: ErrorEvent):
    """Понятные отказы (OrderError) показываем человеку."""
    if event.update.callback_query:
        await event.update.callback_query.answer(str(event.exception)[:200], show_alert=True)
    elif event.update.message:
        await event.update.message.answer(str(event.exception))


async def send_files(bot, store, chat_id, file_ids):
    for file_id in file_ids:
        row = store.file(file_id)
        await bot.send_document(chat_id, FSInputFile(store.file_path(row), filename=row["name"]))


async def flush(bot, store, target, render):
    """Отправляет накопленные уведомления. render(item, data) -> (чат, текст, кнопки)."""
    for item in store.outbox_due(target):
        try:
            chat_id, text, markup = render(item, json.loads(item["data"]))
            await bot.send_message(chat_id, text, reply_markup=markup)
            await send_files(bot, store, chat_id, json.loads(item["file_ids"]))
        except TelegramRetryAfter as e:
            store.outbox_retry(item["id"], e.retry_after, count=False)
        except TelegramNetworkError:
            store.outbox_retry(item["id"], 15, count=False)
        except (TelegramAPIError, OSError, LookupError, TypeError, OrderError) as e:
            log.warning("Уведомление %s не отправлено: %s", item["id"], e)
            if isinstance(e, TelegramForbiddenError) or item["attempts"] >= 4:
                store.outbox_failed(item, str(e))
            else:
                store.outbox_retry(item["id"], 30 * (item["attempts"] + 1))
        else:
            store.outbox_sent(item["id"])


async def every(seconds, job):
    while True:
        try:
            await job()
        except Exception:
            log.exception("Ошибка фоновой задачи")
        await asyncio.sleep(seconds)
