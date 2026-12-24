"""Временный пульт админа и автора, пока нет бота 2. Запуск: python -m studbaza.admin --help"""
import argparse
from pathlib import Path

from . import config, store as s, texts as t

ME = 0  # «кто проверил» для действий из пульта


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m studbaza.admin", description="Пульт управления заказами")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, help, *args):
        c = sub.add_parser(name, help=help)
        for a in args:
            multi = a == "files"
            number = a in ("order", "payment", "price")
            c.add_argument(a, type=int if number else str, nargs="+" if multi else None)
        return c

    add("list", "активные заказы и платежи на проверке")
    add("price", "назвать цену", "order", "price")
    add("decline", "отказать в заявке", "order", "reason")
    add("confirm", "подтвердить платёж (деньги уже на счёте!)", "payment")
    add("reject", "отклонить платёж", "payment", "reason")
    add("take", "взять заказ за автора", "order")
    add("submit", "сдать работу за автора", "order", "files")
    add("approve", "принять работу", "order").add_argument("--preview", help="пример с водяным знаком")
    add("return", "вернуть работу автору", "order", "reason")
    add("say", "написать клиенту", "order", "text")
    a = p.parse_args(argv)

    db = s.Store(config.load().data_dir)

    def load(path):
        return db.save_bytes(path, Path(path).read_bytes())

    try:
        if a.cmd == "list":
            for o in db.db.execute("SELECT * FROM orders WHERE status NOT IN ('draft','closed','cancelled') ORDER BY id"):
                print(f"№{o['id']}  {t.STATUS[o['status']]}  |  {o['service']}  |  до {o['deadline']}  |  "
                      + (t.money(o["price"]) if o["price"] else "без цены"))
            for x in db.db.execute("SELECT * FROM payments WHERE status='pending'"):
                print(f"Платёж №{x['id']}  заказ №{x['order_id']}  {t.money(x['amount'])}  "
                      f"чек: {db.file_path(db.file(x['receipt_id']))}")
            return
        elif a.cmd == "price": db.set_price(a.order, ME, a.price)
        elif a.cmd == "decline": db.decline(a.order, ME, a.reason)
        elif a.cmd == "confirm": db.confirm_payment(a.payment, ME)
        elif a.cmd == "reject": db.reject_payment(a.payment, ME, a.reason)
        elif a.cmd == "take": db.take_order(a.order, ME)
        elif a.cmd == "submit": db.submit_work(a.order, ME, [load(f) for f in a.files])
        elif a.cmd == "approve": db.approve_work(a.order, ME, load(a.preview) if a.preview else None)
        elif a.cmd == "return": db.return_work(a.order, ME, a.reason)
        elif a.cmd == "say": db.message_to_client(a.order, "admin", ME, a.text)
        print("Готово")
    except (s.OrderError, OSError) as e:
        raise SystemExit(f"Ошибка: {e}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
