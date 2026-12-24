"""База заявок и правила заказа. Здесь нет ничего про Telegram:
этим модулем пользуются клиентский бот, рабочий бот и сайт.

Каждое действие выполняется одной транзакцией и проверяет текущий статус,
поэтому двойное нажатие или два автора одновременно не ломают заказ.
Уведомления кладутся в таблицу outbox в той же транзакции.
"""
import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

DAY = 86400
REVISION_DAYS = 30
MAX_ORDER_FILES = 10
LEAD_FIELDS = ("audience", "service", "description", "deadline")
LEAD_WAIT = 15 * 60  # столько ждём, что клиент с сайта отправит заявку в боте

AUTHOR, ADMIN, OWNER = "author", "admin", "owner"

DRAFT = "draft"                    # клиент ещё заполняет
NEW = "new"                        # ждёт проверки и цены
WAIT_PREPAY = "wait_prepay"        # цена названа, ждём 50%
PREPAY_CHECK = "prepay_check"      # чек на проверке
OPEN = "open"                      # видна авторам
IN_PROGRESS = "in_progress"
WORK_CHECK = "work_check"          # админ проверяет работу
WAIT_FINAL = "wait_final"          # клиент видел пример, ждём остаток
FINAL_CHECK = "final_check"
DELIVERED = "delivered"            # файл отправлен, идут 30 дней доработок
REVISION = "revision"
CLOSED = "closed"
CANCELLED = "cancelled"

CHAT_STATUSES = (IN_PROGRESS, WORK_CHECK, WAIT_FINAL, FINAL_CHECK, DELIVERED, REVISION)

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS staff(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT,
  role TEXT NOT NULL CHECK(role IN ('author','admin','owner')),
  status TEXT NOT NULL CHECK(status IN ('pending','active','rejected','blocked')),
  about TEXT, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  source TEXT NOT NULL DEFAULT 'telegram',
  status TEXT NOT NULL,
  audience TEXT, service TEXT, description TEXT, deadline TEXT,
  price INTEGER, author_fee INTEGER, author_id INTEGER, version INTEGER NOT NULL DEFAULT 0,
  delivered_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS orders_client ON orders(client_id);
CREATE INDEX IF NOT EXISTS orders_status ON orders(status);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id),
  kind TEXT NOT NULL CHECK(kind IN ('task','receipt','result','preview','message')),
  version INTEGER NOT NULL DEFAULT 0,
  name TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS files_order ON files(order_id);
CREATE INDEX IF NOT EXISTS files_hash ON files(sha256);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id),
  part TEXT NOT NULL CHECK(part IN ('prepay','final')), amount INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','rejected')),
  receipt_id INTEGER NOT NULL REFERENCES files(id),
  checked_by INTEGER, reason TEXT, created_at INTEGER NOT NULL, checked_at INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_payment ON payments(order_id, part) WHERE status != 'rejected';
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id),
  sender TEXT NOT NULL CHECK(sender IN ('client','author','admin')),
  sender_id INTEGER NOT NULL, text TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS leads(
  token TEXT PRIMARY KEY, audience TEXT NOT NULL, service TEXT NOT NULL, description TEXT NOT NULL,
  deadline TEXT NOT NULL, contact TEXT NOT NULL, client_id INTEGER, order_id INTEGER,
  reported INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS lilbro(
  id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('user','assistant')), text TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS lilbro_client ON lilbro(client_id, created_at);
CREATE TABLE IF NOT EXISTS reviews(
  order_id INTEGER PRIMARY KEY REFERENCES orders(id),
  rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
  text TEXT, may_publish INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, actor TEXT NOT NULL,
  old TEXT, new TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, target TEXT NOT NULL CHECK(target IN ('client','staff')),
  client_id INTEGER, order_id INTEGER, kind TEXT NOT NULL, data TEXT NOT NULL,
  file_ids TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0,
  next_at INTEGER NOT NULL DEFAULT 0, sent_at INTEGER, error TEXT, created_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS outbox_todo ON outbox(target, next_at) WHERE sent_at IS NULL AND error IS NULL;
"""


class OrderError(Exception):
    """Действие сейчас невозможно. Текст можно показать человеку."""


def prepay_amount(price):
    return (price + 1) // 2


class Store:
    def __init__(self, data_dir, now=lambda: int(time.time())):
        self.dir = Path(data_dir)
        self.files_dir = self.dir / "files"
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.now = now
        self.db = sqlite3.connect(self.dir / "studbaza.db", timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        with self.tx():  # база, созданная до появления оплаты автора
            if "author_fee" not in [r["name"] for r in self._all("PRAGMA table_info(orders)")]:
                self.db.execute("ALTER TABLE orders ADD COLUMN author_fee INTEGER")

    def close(self):
        self.db.close()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- внутреннее ---

    def _one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def _all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def _need(self, order_id, allowed, client_id=None):
        order = self._one("SELECT * FROM orders WHERE id=?", order_id)
        if order is None or (client_id is not None and order["client_id"] != client_id):
            raise OrderError("Заказ не найден.")
        if order["status"] not in allowed:
            raise OrderError("Это действие сейчас недоступно: статус заказа уже изменился.")
        return order

    def _move(self, order, new, actor, **fields):
        fields.update(status=new, updated_at=self.now())
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE orders SET {sets} WHERE id=?", (*fields.values(), order["id"]))
        self.db.execute("INSERT INTO events(order_id,actor,old,new,created_at) VALUES(?,?,?,?,?)",
                        (order["id"], actor, order["status"], new, self.now()))

    def _notify(self, target, kind, order_id=None, client_id=None, files=(), **data):
        self.db.execute(
            "INSERT INTO outbox(target,client_id,order_id,kind,data,file_ids,created_at) VALUES(?,?,?,?,?,?,?)",
            (target, client_id, order_id, kind, json.dumps(data, ensure_ascii=False),
             json.dumps(list(files)), self.now()))

    def _add_file(self, order_id, kind, file, version=0):
        name, path, digest = file
        return self.db.execute(
            "INSERT INTO files(order_id,kind,version,name,path,sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            (order_id, kind, version, name, path, digest, self.now())).lastrowid

    # --- файлы ---

    def save_bytes(self, name, content: bytes):
        """Кладёт файл на диск. Файлы храним сами: file_id одного бота не работает в другом."""
        name = Path(name).name or "file"
        path = f"{uuid.uuid4().hex}{Path(name).suffix[:10]}"
        (self.files_dir / path).write_bytes(content)
        return name, path, hashlib.sha256(content).hexdigest()

    def discard(self, file):
        (self.files_dir / file[1]).unlink(missing_ok=True)

    def file(self, file_id):
        return self._one("SELECT * FROM files WHERE id=?", file_id)

    def file_path(self, row):
        return self.files_dir / row["path"]

    def order_files(self, order_id, kind, version=None):
        return [r["id"] for r in self._all(
            "SELECT id FROM files WHERE order_id=? AND kind=? AND (? IS NULL OR version=?) ORDER BY id",
            order_id, kind, version, version)]

    # --- клиент ---

    def upsert_client(self, client_id, name, username=None):
        self.db.execute(
            "INSERT INTO clients VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, username=excluded.username",
            (client_id, name, username, self.now()))

    def client(self, client_id):
        return self._one("SELECT * FROM clients WHERE id=?", client_id)

    def start_draft(self, client_id, source="telegram"):
        with self.tx():
            old = self._all("SELECT f.path FROM files f JOIN orders o ON o.id=f.order_id "
                            "WHERE o.client_id=? AND o.status=?", client_id, DRAFT)
            self.db.execute("DELETE FROM files WHERE order_id IN (SELECT id FROM orders WHERE client_id=? AND status=?)",
                            (client_id, DRAFT))
            self.db.execute("DELETE FROM orders WHERE client_id=? AND status=?", (client_id, DRAFT))
            t = self.now()
            order_id = self.db.execute(
                "INSERT INTO orders(client_id,source,status,created_at,updated_at) VALUES(?,?,?,?,?)",
                (client_id, source, DRAFT, t, t)).lastrowid
        for row in old:
            (self.files_dir / row["path"]).unlink(missing_ok=True)
        return order_id

    def add_task_file(self, order_id, client_id, file):
        with self.tx():
            self._need(order_id, (DRAFT,), client_id)
            count = self._one("SELECT count(*) FROM files WHERE order_id=?", order_id)[0]
            if count >= MAX_ORDER_FILES:
                raise OrderError(f"К заявке можно приложить не больше {MAX_ORDER_FILES} файлов.")
            self._add_file(order_id, "task", file)
            return count + 1

    def submit_order(self, order_id, client_id, audience, service, description, deadline):
        with self.tx():
            order = self._need(order_id, (DRAFT,), client_id)
            self._move(order, NEW, "client", audience=audience, service=service,
                       description=description, deadline=deadline)
            files = [r["id"] for r in self._all("SELECT id FROM files WHERE order_id=?", order_id)]
            self._notify("staff", "new_order", order_id, files=files)

    def order(self, order_id, client_id=None):
        order = self._one("SELECT * FROM orders WHERE id=?", order_id)
        if order is None or (client_id is not None and order["client_id"] != client_id):
            raise OrderError("Заказ не найден.")
        return order

    def client_orders(self, client_id, limit=20):
        return self._all("SELECT * FROM orders WHERE client_id=? AND status!=? ORDER BY id DESC LIMIT ?",
                         client_id, DRAFT, limit)

    def cancel(self, order_id, client_id):
        """Сам клиент отменяет только до оплаты. Дальше возврат решает человек."""
        with self.tx():
            order = self._need(order_id, (NEW, WAIT_PREPAY), client_id)
            self._move(order, CANCELLED, "client")
            self._notify("staff", "cancelled", order_id)

    def due(self, order):
        """Что сейчас должен оплатить клиент: (часть, сумма) или None."""
        if order["status"] == WAIT_PREPAY:
            return "prepay", prepay_amount(order["price"])
        if order["status"] == WAIT_FINAL:
            return "final", order["price"] - prepay_amount(order["price"])
        return None

    def submit_receipt(self, order_id, client_id, file):
        with self.tx():
            order = self._need(order_id, (WAIT_PREPAY, WAIT_FINAL), client_id)
            part, amount = self.due(order)
            duplicate = self._one("SELECT order_id FROM files WHERE kind='receipt' AND sha256=? LIMIT 1", file[2])
            fid = self._add_file(order_id, "receipt", file)
            pid = self.db.execute(
                "INSERT INTO payments(order_id,part,amount,receipt_id,created_at) VALUES(?,?,?,?,?)",
                (order_id, part, amount, fid, self.now())).lastrowid
            self._move(order, PREPAY_CHECK if part == "prepay" else FINAL_CHECK, "client")
            self._notify("staff", "receipt", order_id, files=[fid], payment_id=pid, part=part, amount=amount,
                         duplicate_of=duplicate["order_id"] if duplicate else None)

    def request_revision(self, order_id, client_id, text):
        """Правки: после просмотра примера или в течение 30 дней после выдачи."""
        with self.tx():
            order = self._need(order_id, (WAIT_FINAL, DELIVERED), client_id)
            if order["status"] == DELIVERED and self.now() > order["delivered_at"] + REVISION_DAYS * DAY:
                raise OrderError(f"Срок бесплатных доработок ({REVISION_DAYS} дней) закончился.")
            self._move(order, REVISION, "client")
            self._message(order_id, "client", client_id, text)
            self._notify("staff", "revision", order_id, to=order["author_id"], text=text)

    def _message(self, order_id, sender, sender_id, text):
        self.db.execute("INSERT INTO messages(order_id,sender,sender_id,text,created_at) VALUES(?,?,?,?,?)",
                        (order_id, sender, sender_id, text, self.now()))

    def message_from_client(self, order_id, client_id, text, file=None):
        with self.tx():
            order = self._need(order_id, CHAT_STATUSES, client_id)
            self._message(order_id, "client", client_id, text)
            files = [self._add_file(order_id, "message", file)] if file else []
            self._notify("staff", "client_message", order_id, files=files, to=order["author_id"], text=text)

    def call_human(self, client_id, text):
        with self.tx():
            self._message(None, "client", client_id, text)
            self._notify("staff", "help", client_id=client_id, text=text)

    def rate(self, order_id, client_id, rating):
        with self.tx():
            self._need(order_id, (CLOSED,), client_id)
            if self._one("SELECT 1 FROM reviews WHERE order_id=?", order_id):
                raise OrderError("Вы уже оценили этот заказ. Спасибо!")
            self.db.execute("INSERT INTO reviews(order_id,rating,created_at) VALUES(?,?,?)",
                            (order_id, rating, self.now()))
            self._notify("staff", "rating", order_id, rating=rating)

    def review_text(self, order_id, client_id, text):
        with self.tx():
            self._need(order_id, (CLOSED,), client_id)
            done = self.db.execute("UPDATE reviews SET text=? WHERE order_id=? AND text IS NULL", (text, order_id))
            if not done.rowcount:
                raise OrderError("Отзыв к этому заказу уже есть.")
            self._notify("staff", "review", order_id, text=text)

    def review_consent(self, order_id, client_id, allowed):
        with self.tx():
            self._need(order_id, (CLOSED,), client_id)
            self.db.execute("UPDATE reviews SET may_publish=? WHERE order_id=?", (int(allowed), order_id))

    # --- админ ---

    def set_price(self, order_id, admin_id, price, author_fee):
        """Цена для клиента и сумма, которую получит автор. Клиент сумму автора не видит."""
        if price < 2:
            raise OrderError("Цена должна быть больше нуля.")
        if not 0 < author_fee <= price:
            raise OrderError("Оплата автора должна быть больше нуля и не больше цены.")
        with self.tx():
            order = self._need(order_id, (NEW, WAIT_PREPAY))
            self._move(order, WAIT_PREPAY, f"admin:{admin_id}", price=price, author_fee=author_fee)
            self._notify("client", "priced", order_id, order["client_id"])

    def decline(self, order_id, admin_id, reason):
        with self.tx():
            order = self._need(order_id, (NEW, WAIT_PREPAY))
            self._move(order, CANCELLED, f"admin:{admin_id}")
            self._notify("client", "declined", order_id, order["client_id"], reason=reason)

    def _pending(self, payment_id):
        pay = self._one("SELECT * FROM payments WHERE id=?", payment_id)
        if pay is None or pay["status"] != "pending":
            raise OrderError("Платёж не найден или уже проверен.")
        return pay

    def confirm_payment(self, payment_id, admin_id):
        """Только после того, как админ увидел деньги на счёте."""
        with self.tx():
            pay = self._pending(payment_id)
            order = self._need(pay["order_id"], (PREPAY_CHECK, FINAL_CHECK))
            self.db.execute("UPDATE payments SET status='confirmed', checked_by=?, checked_at=? WHERE id=?",
                            (admin_id, self.now(), payment_id))
            actor = f"admin:{admin_id}"
            if pay["part"] == "prepay":
                self._move(order, OPEN, actor)
                self._notify("client", "prepay_ok", order["id"], order["client_id"])
                self._notify("staff", "order_open", order["id"])
            else:
                self._deliver(order, actor)

    def reject_payment(self, payment_id, admin_id, reason):
        with self.tx():
            pay = self._pending(payment_id)
            order = self._need(pay["order_id"], (PREPAY_CHECK, FINAL_CHECK))
            self.db.execute("UPDATE payments SET status='rejected', checked_by=?, checked_at=?, reason=? WHERE id=?",
                            (admin_id, self.now(), reason, payment_id))
            self._move(order, WAIT_PREPAY if pay["part"] == "prepay" else WAIT_FINAL, f"admin:{admin_id}")
            self._notify("client", "payment_rejected", order["id"], order["client_id"], reason=reason)

    def _fully_paid(self, order_id):
        return self._one("SELECT 1 FROM payments WHERE order_id=? AND part='final' AND status='confirmed'",
                         order_id) is not None

    def _deliver(self, order, actor):
        """Единственное место, откуда клиенту уходит готовая работа."""
        if not self._fully_paid(order["id"]):
            raise OrderError("Нельзя выдать работу: остаток не подтверждён.")
        files = [r["id"] for r in self._all("SELECT id FROM files WHERE order_id=? AND kind='result' AND version=?",
                                            order["id"], order["version"])]
        # 30 дней считаются от первой выдачи, доработки срок не продлевают
        self._move(order, DELIVERED, actor, delivered_at=order["delivered_at"] or self.now())
        self._notify("client", "delivered", order["id"], order["client_id"], files=files)

    def approve_work(self, order_id, admin_id, preview=None):
        """Работа принята. До полной оплаты клиент получает только пример preview."""
        with self.tx():
            order = self._need(order_id, (WORK_CHECK,))
            actor = f"admin:{admin_id}"
            if self._fully_paid(order_id):
                self._deliver(order, actor)
                return
            if preview is None:
                raise OrderError("Приложите пример работы с водяным знаком: остаток ещё не оплачен.")
            if self._one("SELECT 1 FROM files WHERE order_id=? AND kind='result' AND sha256=?", order_id, preview[2]):
                raise OrderError("Это сама работа, а не пример. Клиент ещё не оплатил остаток.")
            fid = self._add_file(order_id, "preview", preview, order["version"])
            self._move(order, WAIT_FINAL, actor)
            self._notify("client", "preview", order_id, order["client_id"], files=[fid])

    def return_work(self, order_id, admin_id, reason):
        with self.tx():
            order = self._need(order_id, (WORK_CHECK,))
            self._move(order, REVISION, f"admin:{admin_id}")
            self._notify("staff", "work_returned", order_id, to=order["author_id"], text=reason)

    def needs_preview(self, order_id):
        self._need(order_id, (WORK_CHECK,))
        return not self._fully_paid(order_id)

    def release(self, order_id, admin_id):
        """Снимает автора: заказ снова видят все."""
        with self.tx():
            order = self._need(order_id, (IN_PROGRESS, REVISION))
            paths = self._drop_unsent_work(order)
            self._move(order, OPEN, f"admin:{admin_id}", author_id=None)
            self._notify("staff", "released", order_id, to=order["author_id"])
            self._notify("staff", "order_open", order_id)
        for path in paths:
            (self.files_dir / path).unlink(missing_ok=True)

    def refund(self, order_id, admin_id, reason):
        """Отмена после оплаты. Деньги админ возвращает сам, бот только записывает."""
        with self.tx():
            order = self._need(order_id, (OPEN, IN_PROGRESS, WORK_CHECK, WAIT_FINAL, DELIVERED, REVISION))
            self._move(order, CANCELLED, f"admin:{admin_id}")
            self._message(order_id, "admin", admin_id, f"Отмена с возвратом: {reason}")
            self._notify("client", "refunded", order_id, order["client_id"], reason=reason)
            if order["author_id"] is not None:
                self._notify("staff", "stopped", order_id, to=order["author_id"])

    def answer_client(self, client_id, admin_id, text):
        """Ответ на обращение «Позвать человека»."""
        if not self.client(client_id):
            raise OrderError("Клиент не найден.")
        with self.tx():
            self._message(None, "admin", admin_id, text)
            self._notify("client", "answer", client_id=client_id, text=text)

    def active_orders(self, limit=40):
        return self._all("SELECT * FROM orders WHERE status NOT IN (?,?,?) ORDER BY id LIMIT ?",
                         DRAFT, CLOSED, CANCELLED, limit)

    def pending_payment(self, order_id):
        return self._one("SELECT * FROM payments WHERE order_id=? AND status='pending'", order_id)

    def payment(self, payment_id):
        return self._one("SELECT * FROM payments WHERE id=?", payment_id)

    def history(self, order_id, limit=10):
        rows = self._all("SELECT * FROM messages WHERE order_id=? ORDER BY id DESC LIMIT ?", order_id, limit)
        return rows[::-1]

    # --- команда ---

    def ensure_owner(self, owner_id):
        """Владелец задаётся только настройкой OWNER_ID."""
        with self.tx():
            self.db.execute("UPDATE staff SET role='admin' WHERE role='owner' AND id!=?", (owner_id,))
            self.db.execute("INSERT INTO staff VALUES(?,'Владелец',NULL,'owner','active',NULL,?) "
                            "ON CONFLICT(id) DO UPDATE SET role='owner', status='active'", (owner_id, self.now()))

    def staff(self, staff_id):
        return self._one("SELECT * FROM staff WHERE id=?", staff_id)

    def is_staff(self, staff_id, *roles):
        row = self.staff(staff_id)
        return bool(row and row["status"] == "active" and (not roles or row["role"] in roles))

    def team(self):
        return self._all("SELECT * FROM staff WHERE status IN ('active','pending','blocked') ORDER BY status, role, name")

    def update_staff_name(self, staff_id, name, username):
        self.db.execute("UPDATE staff SET name=?, username=? WHERE id=?", (name, username, staff_id))

    def apply(self, staff_id, name, username, about):
        with self.tx():
            row = self.staff(staff_id)
            if row and row["status"] != "rejected":
                raise OrderError("Ваша анкета уже есть у администраторов.")
            self.db.execute("INSERT OR REPLACE INTO staff VALUES(?,?,?,'author','pending',?,?)",
                            (staff_id, name, username, about, self.now()))
            self._notify("staff", "application", staff_id=staff_id)

    def decide_application(self, staff_id, accept):
        with self.tx():
            done = self.db.execute("UPDATE staff SET status=? WHERE id=? AND status='pending'",
                                   ("active" if accept else "rejected", staff_id))
            if not done.rowcount:
                raise OrderError("Анкета уже рассмотрена.")
            self._notify("staff", "app_accepted" if accept else "app_rejected", to=staff_id)

    def change_staff(self, actor_id, staff_id, role=None, status=None):
        """Админ управляет авторами, владелец ещё и админами."""
        with self.tx():
            actor, row = self.staff(actor_id), self.staff(staff_id)
            if not row or row["status"] not in ("active", "blocked"):
                raise OrderError("Человек не найден в команде.")
            if row["role"] == OWNER or (actor["role"] != OWNER and (role or row["role"] != AUTHOR)):
                raise OrderError("Это может сделать только владелец.")
            if role not in (None, AUTHOR, ADMIN) or status not in (None, "active", "blocked"):
                raise OrderError("Неизвестная роль.")
            self.db.execute("UPDATE staff SET role=?, status=? WHERE id=?",
                            (role or row["role"], status or row["status"], staff_id))

    # --- автор ---

    def open_orders(self, limit=40):
        return self._all("SELECT * FROM orders WHERE status=? ORDER BY id LIMIT ?", OPEN, limit)

    def author_orders(self, author_id, limit=40):
        return self._all("SELECT * FROM orders WHERE author_id=? AND status NOT IN (?,?) ORDER BY id LIMIT ?",
                         author_id, CLOSED, CANCELLED, limit)

    def take_order(self, order_id, author_id):
        with self.tx():
            order = self._need(order_id, (OPEN,))
            self._move(order, IN_PROGRESS, f"author:{author_id}", author_id=author_id)
            self._notify("client", "taken", order_id, order["client_id"])
            self._notify("staff", "taken", order_id)
            files = self.order_files(order_id, "task")
            self._notify("staff", "assigned", order_id, files=files, to=author_id)

    def _own_work(self, order_id, author_id):
        order = self._need(order_id, (IN_PROGRESS, REVISION))
        if order["author_id"] != author_id:
            raise OrderError("Этот заказ ведёт другой автор.")
        return order

    def _drop_unsent_work(self, order):
        """Удаляет файлы, которые автор загрузил, но не сдал."""
        where = "order_id=? AND kind='result' AND version>?"
        paths = [r["path"] for r in self._all(f"SELECT path FROM files WHERE {where}", order["id"], order["version"])]
        self.db.execute(f"DELETE FROM files WHERE {where}", (order["id"], order["version"]))
        return paths

    def start_work_upload(self, order_id, author_id):
        with self.tx():
            paths = self._drop_unsent_work(self._own_work(order_id, author_id))
        for path in paths:
            (self.files_dir / path).unlink(missing_ok=True)

    def add_work_file(self, order_id, author_id, file):
        """Файл ждёт сдачи: до submit_work его никто не видит."""
        with self.tx():
            version = self._own_work(order_id, author_id)["version"] + 1
            count = len(self.order_files(order_id, "result", version))
            if count >= MAX_ORDER_FILES:
                raise OrderError(f"Можно сдать не больше {MAX_ORDER_FILES} файлов. Соберите их в архив.")
            self._add_file(order_id, "result", file, version)
            return count + 1

    def submit_work(self, order_id, author_id, files=()):
        with self.tx():
            order = self._own_work(order_id, author_id)
            version = order["version"] + 1
            for file in files:
                self._add_file(order_id, "result", file, version)
            ids = self.order_files(order_id, "result", version)
            if not ids:
                raise OrderError("Приложите файл с работой.")
            self._move(order, WORK_CHECK, f"author:{author_id}", version=version)
            self._notify("staff", "work_submitted", order_id, files=ids)

    def message_to_client(self, order_id, sender, sender_id, text):
        with self.tx():
            order = self._need(order_id, CHAT_STATUSES)
            if sender == "author" and order["author_id"] != sender_id:
                raise OrderError("Этот заказ ведёт другой автор.")
            self._message(order_id, sender, sender_id, text)
            self._notify("client", "message", order_id, order["client_id"], text=text)

    # --- заявки с сайта ---

    def add_lead(self, audience, service, description, deadline, contact):
        """Заявка с сайта. Возвращает секретный код для ссылки в бота."""
        token = secrets.token_urlsafe(16)
        self.db.execute("INSERT INTO leads(token,audience,service,description,deadline,contact,created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (token, audience, service, description, deadline, contact, self.now()))
        return token

    def claim_lead(self, token, client_id):
        """Клиент открыл ссылку с сайта: переносит заявку в его черновик."""
        lead = self._one("SELECT * FROM leads WHERE token=?", token)
        if lead is None or lead["client_id"] not in (None, client_id):
            raise OrderError("Заявка с сайта не найдена. Оформите её здесь: «Новая заявка».")
        if self._one("SELECT 1 FROM orders WHERE id=? AND status!=?", lead["order_id"], DRAFT):
            raise OrderError(f"Эта заявка уже отправлена, её номер {lead['order_id']}. Она в разделе «Мои заказы».")
        order_id = self.start_draft(client_id, "site")
        self.db.execute("UPDATE leads SET client_id=?, order_id=? WHERE token=?", (client_id, order_id, token))
        return order_id, lead

    def report_lost_leads(self):
        """Клиент заполнил форму на сайте, но в боте заявку не отправил: сообщает админам его контакт."""
        with self.tx():
            rows = self._all("SELECT * FROM leads l WHERE reported=0 AND created_at<? AND NOT EXISTS("
                             "SELECT 1 FROM orders WHERE id=l.order_id AND status!=?)", self.now() - LEAD_WAIT, DRAFT)
            for lead in rows:
                self.db.execute("UPDATE leads SET reported=1 WHERE token=?", (lead["token"],))
                self._notify("staff", "site_lead", contact=lead["contact"], **{k: lead[k] for k in LEAD_FIELDS})
        return len(rows)

    # --- Lilbro ---

    def lilbro_add(self, client_id, role, text):
        self.db.execute("INSERT INTO lilbro(client_id,role,text,created_at) VALUES(?,?,?,?)",
                        (client_id, role, text, self.now()))

    def lilbro_used(self, client_id):
        """Сколько сообщений клиент написал Lilbro за последние сутки."""
        return self._one("SELECT count(*) FROM lilbro WHERE client_id=? AND role='user' AND created_at>?",
                         client_id, self.now() - DAY)[0]

    def lilbro_history(self, client_id, limit=20):
        rows = self._all("SELECT role, text FROM lilbro WHERE client_id=? AND created_at>? ORDER BY id DESC LIMIT ?",
                         client_id, self.now() - DAY, limit)[::-1]
        while rows and rows[0]["role"] != "user":  # разговор должен начинаться с клиента
            rows.pop(0)
        return [(r["role"], r["text"]) for r in rows]

    # --- фоновое ---

    def remind_payments(self):
        """Одно напоминание, если счёт ждёт оплаты больше суток."""
        with self.tx():
            rows = self._all(
                "SELECT * FROM orders o WHERE status IN (?,?) AND updated_at<? AND NOT EXISTS("
                "SELECT 1 FROM outbox WHERE order_id=o.id AND kind='pay_reminder' AND created_at>=o.updated_at)",
                WAIT_PREPAY, WAIT_FINAL, self.now() - DAY)
            for order in rows:
                self._notify("client", "pay_reminder", order["id"], order["client_id"])
        return len(rows)

    def close_expired(self):
        """Закрывает заказы, у которых прошли 30 дней доработок, и просит отзыв."""
        with self.tx():
            rows = self._all("SELECT * FROM orders WHERE status=? AND delivered_at<?",
                             DELIVERED, self.now() - REVISION_DAYS * DAY)
            for order in rows:
                self._move(order, CLOSED, "system")
                self._notify("client", "ask_review", order["id"], order["client_id"])
        return len(rows)

    def outbox_due(self, target, limit=20):
        return self._all("SELECT * FROM outbox WHERE target=? AND sent_at IS NULL AND error IS NULL "
                         "AND next_at<=? ORDER BY id LIMIT ?", target, self.now(), limit)

    def outbox_sent(self, item_id):
        self.db.execute("UPDATE outbox SET sent_at=? WHERE id=?", (self.now(), item_id))

    def outbox_retry(self, item_id, delay, count=True):
        self.db.execute("UPDATE outbox SET next_at=?, attempts=attempts+? WHERE id=?",
                        (self.now() + delay, int(count), item_id))

    def outbox_failed(self, item, error):
        with self.tx():
            self.db.execute("UPDATE outbox SET error=? WHERE id=?", (error[:500], item["id"]))
            to = json.loads(item["data"]).get("to")
            if item["target"] == "client" or to is not None:
                who = "клиенту" if item["target"] == "client" else "автору"
                self._notify("staff", "not_reached", item["order_id"], client_id=item["client_id"],
                             who=who, person=item["client_id"] or to, text=error[:300])
