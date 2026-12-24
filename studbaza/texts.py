"""Тексты двух ботов. Правьте здесь, код трогать не нужно."""
from . import store as s

BTN_NEW, BTN_ORDERS = "📝 Новая заявка", "📦 Мои заказы"
BTN_RULES, BTN_HELP = "📋 Правила", "🆘 Позвать человека"

AUDIENCES = ["Студент", "Предприниматель", "Компания"]
SERVICES = ["Презентация", "Дизайн", "Тексты и редактура", "Таблицы и расчёты", "Сайт или бот", "Другое"]

WELCOME = ("Здравствуйте! Это StudBaza.\n\nЗдесь можно оставить заявку, оплатить заказ, "
           "следить за статусом и переписываться с автором.")
LILBRO_HELLO = ("🤖 Привет! Я Lilbro, ИИ-помощник StudBaza. Напишите, что нужно сделать и к какому сроку, "
                "и я помогу собрать заявку. Или просто задайте вопрос.\n\n"
                "Я программа и могу ошибаться. Не присылайте мне личные данные.")
LILBRO_DOWN = f"Сейчас не могу ответить. Воспользуйтесь меню ниже или нажмите «{BTN_HELP}»."
LILBRO_LIMIT = f"На сегодня это все сообщения, на которые я могу ответить. Заказы доступны в меню, а с вопросом поможет «{BTN_HELP}»."
LILBRO_HUMAN = "Передал ваш вопрос администратору, ответ придёт сюда."
LILBRO_ORDER = "Собрал заявку, на следующем шаге вы сможете всё проверить."
RULES = ("Как проходит заказ:\n\n"
         "1. Вы оставляете заявку, администратор называет цену.\n"
         "2. Вы платите 50% и присылаете чек. Работа начинается, когда администратор увидит деньги на счёте.\n"
         "3. Когда работа готова, вы получаете часть для просмотра с водяным знаком. Если нужны правки, скажите об этом сразу.\n"
         "4. Вы платите остаток, и бот присылает работу целиком.\n"
         f"5. Ещё {s.REVISION_DAYS} дней после этого доработки по исходному заданию бесплатны.\n\n"
         "Отменить заявку самому можно до оплаты. Возвраты и споры решает человек: кнопка «Позвать человека».\n"
         "Не присылайте номера карт и пароли.")

STATUS = {
    s.NEW: "на проверке, скоро назовём цену",
    s.WAIT_PREPAY: "ждёт предоплаты",
    s.PREPAY_CHECK: "проверяем предоплату",
    s.OPEN: "подбираем автора",
    s.IN_PROGRESS: "в работе",
    s.WORK_CHECK: "проверяем качество",
    s.WAIT_FINAL: "готов, ждёт оплаты остатка",
    s.FINAL_CHECK: "проверяем оплату остатка",
    s.DELIVERED: "выдан, доступны доработки",
    s.REVISION: "на доработке",
    s.CLOSED: "завершён",
    s.CANCELLED: "отменён",
}


def money(amount):
    return f"{amount:,}".replace(",", " ") + " сум"


def order_card(o):
    lines = [f"Заказ №{o['id']}: {STATUS[o['status']]}", "", f"Услуга: {o['service']}", f"Срок: {o['deadline']}"]
    if o["price"]:
        lines.append(f"Цена: {money(o['price'])}")
    return "\n".join(lines + ["", o["description"]])


def client_notice(kind, o, data):
    n = f"№{o['id']}" if o else ""
    if kind == "priced":
        return (f"Заявка {n} проверена.\n\nЦена: {money(o['price'])}\n"
                f"Предоплата 50%: {money(s.prepay_amount(o['price']))}")
    if kind == "preview":
        rest = o["price"] - s.prepay_amount(o["price"])
        return (f"Ваш заказ {n} готов! Ниже часть работы для просмотра.\n\n"
                f"Осталось оплатить: {money(rest)}. После подтверждения пришлём работу целиком.\n"
                "Если что-то не так, нажмите «Нужны правки».")
    return {
        "declined": f"К сожалению, мы не можем взять заявку {n}.\nПричина: {data.get('reason')}",
        "refunded": f"Заказ {n} отменён, деньги вернёт администратор.\nПричина: {data.get('reason')}",
        "answer": f"Ответ администратора:\n\n{data.get('text')}",
        "pay_reminder": f"Напоминаем: заказ {n} ждёт оплаты. Если передумали или есть вопрос, напишите нам.",
        "prepay_ok": f"Предоплата по заказу {n} получена. Подбираем автора.",
        "taken": f"Автор начал работу над заказом {n}. Ему можно написать.",
        "payment_rejected": (f"Не удалось подтвердить оплату по заказу {n}.\nПричина: {data.get('reason')}\n\n"
                             "Проверьте перевод и пришлите чек ещё раз."),
        "delivered": (f"Готовая работа по заказу {n}. Спасибо!\n\n"
                      f"Бесплатные доработки доступны {s.REVISION_DAYS} дней с первой выдачи."),
        "message": f"Сообщение по заказу {n}:\n\n{data.get('text')}",
        "ask_review": f"Заказ {n} завершён. Оцените, пожалуйста, нашу работу:",
    }[kind]


# --- рабочий бот ---

BTN_FREE, BTN_MY = "🆓 Свободные заказы", "📂 Мои заказы"
BTN_ALL, BTN_TEAM = "🗂 Все заказы", "👥 Команда"

APPLY = ("Это рабочий бот StudBaza для авторов и администраторов.\n\nЧтобы стать автором, расскажите о себе одним "
         "сообщением: что умеете делать, какой опыт, ссылки на примеры.")
STAFF_WELCOME = "Рабочий бот StudBaza. Уведомления о заказах придут сюда, действия в меню ниже."
AUTHOR_RULES = ("Правила: связь с клиентом только через бота, без личных контактов и оплат напрямую. "
                "Не отправляйте клиенту готовую работу или ссылку на неё: файл выдаёт бот после оплаты.")
ROLES = {"author": "автор", "admin": "админ", "owner": "владелец"}
STAFF_STATUS = {"active": "", "pending": ", анкета на рассмотрении", "blocked": ", доступ закрыт"}


def person(row):
    return row["name"] + (f" @{row['username']}" if row["username"] else "") + f" (id {row['id']})"


def author_card(o):
    """Карточка для авторов: без имени клиента и цены для него."""
    fee = money(o["author_fee"]) if o["author_fee"] else "уточните у администратора"
    return (f"Заказ №{o['id']}\nУслуга: {o['service']}\nСрок: {o['deadline']}\n"
            f"Вы получите: {fee}\n\n{o['description']}")


def staff_notice(kind, o, client, data, member=None):
    n = f"№{o['id']}" if o else ""
    text = data.get("text")
    if kind == "new_order":
        return (f"🆕 Заявка {n}\nКлиент: {person(client)}, {o['audience']}\nУслуга: {o['service']}\n"
                f"Срок: {o['deadline']}\n\n{o['description']}")
    if kind == "receipt":
        part = "предоплата" if data["part"] == "prepay" else "остаток"
        warn = (f"\n\n⚠️ Точно такой же файл чека уже присылали по заказу №{data['duplicate_of']}."
                if data.get("duplicate_of") else "")
        return (f"💳 Чек по заказу {n}: {part}, {money(data['amount'])}\nПлатёж №{data['payment_id']}. "
                f"Клиент: {person(client)}\n"
                f"Подтверждайте только после того, как увидите деньги на счёте.{warn}")
    if kind == "application":
        return f"👤 Анкета автора: {person(member)}\n\n{member['about']}"
    if kind == "site_lead":
        return (f"🌐 Заявка с сайта, клиент не дошёл до бота\nСвязаться: {data['contact']}\n{data['audience']}\n"
                f"Услуга: {data['service']}\nСрок: {data['deadline']}\n\n{data['description']}\n\n"
                "Попросите клиента открыть бота: заказ и оплата проходят там.")
    if kind == "order_open":
        return f"🆓 Свободен\n{author_card(o)}"
    if kind == "assigned":
        return f"Заказ ваш!\n{author_card(o)}\n\n{AUTHOR_RULES}"
    if kind == "help":
        return f"🆘 Клиент зовёт человека: {person(client)}\n\n{text}"
    return {
        "cancelled": f"Клиент отменил заявку {n}.",
        "taken": f"Заказ {n} взят в работу. Автор: {person(member) if member else ''}",
        "work_submitted": f"📎 Сдана работа по заказу {n}, проверьте.",
        "work_returned": f"↩️ Заказ {n} вернули на доработку:\n\n{text}",
        "revision": f"✏️ Клиент просит правки по заказу {n}:\n\n{text}",
        "client_message": f"💬 Клиент пишет по заказу {n}:\n\n{text}",
        "released": f"Заказ {n} передан другому автору.",
        "stopped": f"Заказ {n} отменён. Работу можно остановить.",
        "app_accepted": f"Вы в команде! Нажмите /start, чтобы открыть меню.\n\n{AUTHOR_RULES}",
        "app_rejected": "Спасибо за анкету. Сейчас мы не можем взять вас в команду.",
        "rating": f"⭐ Оценка заказа {n}: {data.get('rating')} из 5",
        "review": f"📝 Отзыв о заказе {n}:\n\n{text}",
        "not_reached": f"⚠️ Не доставлено сообщение {data.get('who')} (id {data.get('person')}) {n}: {text}",
    }[kind]
