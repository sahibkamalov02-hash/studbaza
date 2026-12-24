import pytest

from studbaza import store as s

C, A, ADM = 10, 20, 1


@pytest.fixture
def clock():
    return [1_800_000_000]


@pytest.fixture
def db(tmp_path, clock):
    db = s.Store(tmp_path, now=lambda: clock[0])
    db.upsert_client(C, "Клиент")
    yield db
    db.close()


def f(db, body=b"x", name="a.pdf"):
    return db.save_bytes(name, body)


def new(db):
    i = db.start_draft(C)
    db.submit_order(i, C, "Студент", "Дизайн", "Описание", "01.02.2027")
    return i


def pay(db, i, body=b"receipt"):
    db.submit_receipt(i, C, f(db, body))
    return db._one("SELECT max(id) FROM payments")[0]


def to_final(db, price=100_001):
    i = new(db)
    db.set_price(i, ADM, price, 60)
    db.confirm_payment(pay(db, i, b"r1"), ADM)
    db.take_order(i, A)
    db.submit_work(i, A, [f(db, b"SECRET", "work.docx")])
    db.approve_work(i, ADM, f(db, b"preview"))
    return i


def sent_to_client(db):
    out = []
    for r in db._all("SELECT kind, file_ids FROM outbox WHERE target='client' ORDER BY id"):
        out.append((r["kind"], [db.file(x)["kind"] for x in s.json.loads(r["file_ids"])]))
    return out


def test_result_only_after_final_payment(db):
    i = to_final(db)
    assert all("result" not in kinds for _, kinds in sent_to_client(db))
    assert db.due(db.order(i)) == ("final", 50_000)
    db.confirm_payment(pay(db, i, b"r2"), ADM)
    assert sent_to_client(db)[-1] == ("delivered", ["result"])
    assert sum(r["amount"] for r in db._all("SELECT amount FROM payments")) == 100_001


def test_preview_required(db):
    i = new(db)
    db.set_price(i, ADM, 100, 60)
    db.confirm_payment(pay(db, i), ADM)
    db.take_order(i, A)
    db.submit_work(i, A, [f(db)])
    with pytest.raises(s.OrderError):
        db.approve_work(i, ADM)
    assert db.order(i)["status"] == s.WORK_CHECK


def test_double_actions_rejected(db):
    i = new(db)
    db.set_price(i, ADM, 100, 60)
    p = pay(db, i)
    with pytest.raises(s.OrderError):
        pay(db, i)
    db.confirm_payment(p, ADM)
    with pytest.raises(s.OrderError):
        db.confirm_payment(p, ADM)
    db.take_order(i, A)
    with pytest.raises(s.OrderError):
        db.take_order(i, 21)
    with pytest.raises(s.OrderError):
        db.submit_work(i, 21, [f(db)])
    with pytest.raises(s.OrderError):
        db.cancel(i, C)


def test_rejected_receipt_can_be_resent_and_duplicate_flagged(db):
    i = new(db)
    db.set_price(i, ADM, 100, 60)
    db.reject_payment(pay(db, i), ADM, "нет денег")
    pay(db, i)
    last = db._one("SELECT data FROM outbox WHERE kind='receipt' ORDER BY id DESC")
    assert s.json.loads(last["data"])["duplicate_of"] == i


def test_foreign_client_has_no_access(db):
    i = to_final(db)
    for call in (lambda: db.order(i, 99), lambda: db.request_revision(i, 99, "x"),
                 lambda: db.message_from_client(i, 99, "x"), lambda: db.submit_receipt(i, 99, f(db))):
        with pytest.raises(s.OrderError):
            call()


def test_revision_before_and_after_payment(db, clock):
    i = to_final(db)
    db.request_revision(i, C, "правки")
    db.submit_work(i, A, [f(db)])
    db.approve_work(i, ADM, f(db, b"preview2"))
    assert db.order(i)["status"] == s.WAIT_FINAL
    db.confirm_payment(pay(db, i, b"r2"), ADM)
    first = db.order(i)["delivered_at"]
    clock[0] += 5 * s.DAY
    db.request_revision(i, C, "ещё")
    db.submit_work(i, A, [f(db)])
    db.approve_work(i, ADM)  # всё оплачено, пример не нужен
    o = db.order(i)
    assert (o["status"], o["delivered_at"]) == (s.DELIVERED, first)


def test_closes_after_30_days_then_review(db, clock):
    i = to_final(db)
    db.confirm_payment(pay(db, i, b"r2"), ADM)
    with pytest.raises(s.OrderError):
        db.rate(i, C, 5)
    clock[0] += 30 * s.DAY
    assert db.close_expired() == 0
    clock[0] += 1
    with pytest.raises(s.OrderError):
        db.request_revision(i, C, "поздно")
    assert db.close_expired() == 1
    db.rate(i, C, 5)
    with pytest.raises(s.OrderError):
        db.rate(i, C, 1)


def test_new_draft_removes_old_files(db):
    i = db.start_draft(C)
    db.add_task_file(i, C, f(db))
    db.start_draft(C)
    assert not list(db.files_dir.iterdir())


def test_old_database_gets_author_fee(tmp_path):
    db = s.Store(tmp_path)
    db.db.execute("ALTER TABLE orders DROP COLUMN author_fee")
    db.close()
    db = s.Store(tmp_path)
    db.upsert_client(C, "Клиент")
    i = new(db)
    db.set_price(i, ADM, 100, 60)
    assert db.order(i)["author_fee"] == 60
    for bad in (0, 101):
        with pytest.raises(s.OrderError):
            db.set_price(i, ADM, 100, bad)


def test_client_never_sees_author_fee(db):
    from studbaza import texts as t
    i = new(db)
    db.set_price(i, ADM, 200_000, 123_456)
    o = db.order(i)
    assert "123 456" in t.author_card(o)
    assert "123 456" not in t.order_card(o) + t.client_notice("priced", o, {})


def test_payment_reminder_once_per_bill(db, clock):
    i = new(db)
    db.set_price(i, ADM, 100, 60)
    assert db.remind_payments() == 0
    clock[0] += s.DAY + 1
    assert (db.remind_payments(), db.remind_payments()) == (1, 0)
    clock[0] += 5 * s.DAY
    assert db.remind_payments() == 0
    pay(db, i)
    clock[0] += 5 * s.DAY
    assert db.remind_payments() == 0
