"""The Anomaly Detector (app/anomalies.py): every payment of the month in one group, the groups adding up."""
from app import db

URL = "/anomalies?person_id=p_a&month=2026-11"
STATEMENT = db.ROOT / "seed/statements/p_a_2026-11.csv"


def statement(client, text=None):
    body = text.encode() if text else STATEMENT.read_bytes()
    imported = client.post("/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
                           files={"file": (STATEMENT.name, body, "text/csv")})
    assert imported.status_code == 200


def groups(data):
    return {g["key"]: g for g in data["groups"]}


def test_without_a_statement_the_saved_bills_are_sorted_and_add_up(client):
    data = client.get(URL).json()
    bills = [b for b in client.get("/bills?person_id=p_a&month=2026-11").json() if not b["duplicate_of"]]
    assert data["over"] == "bills" and data["count"] == len(bills) > 0
    assert set(groups(data)) == {"saved", "anomaly"}  # a bill is its own record: no "no bill" group
    assert data["total_cents"] == sum(b["total_cents"] for b in bills) == sum(g["cents"] for g in data["groups"])
    flagged = [b for b in bills if b["open_flags"]]
    assert groups(data)["anomaly"]["count"] == len(flagged)


def test_every_card_payment_is_in_exactly_one_group_and_they_add_up_to_the_card_total(client):
    statement(client)
    data = client.get(URL).json()
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    by_key = groups(data)
    assert data["over"] == "card" and [g["key"] for g in data["groups"]] == ["saved", "anomaly", "no_bill"]
    assert data["total_cents"] == space["card_cents"] == sum(g["cents"] for g in data["groups"])
    assert data["count"] == space["lines"] == sum(g["count"] for g in data["groups"])
    assert by_key["saved"]["cents"] <= space["matched_cents"]  # a backed payment that looks off is an anomaly
    kinds = {f["kind"] for f in space["flags"]}
    assert "missing_receipt" in kinds and by_key["no_bill"]["count"] >= 1
    assert {"choose_match", "amount_mismatch"} & kinds and by_key["anomaly"]["count"] >= 1
    assert data["kinds"] == {k: sum(1 for f in space["flags"] if f["kind"] == k) for k in kinds}
    assert [g["label"] for g in data["groups"]] == ["Saved bill", "Anomaly", "No bill saved"]


def test_a_payment_backed_by_a_bill_that_looks_off_is_an_anomaly(client):
    statement(client)
    before = groups(client.get(URL).json())
    with db.session() as conn:
        line = conn.execute("""select l.id, -l.amount_cents as cents, m.bill_id from card_lines l
            join matches m on m.card_line_id = l.id where l.person_id = 'p_a' and not exists
            (select 1 from flags f where f.bill_id = m.bill_id and f.status = 'open') limit 1""").fetchone()
        conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                        values ('f_test', 'unusual_amount', ?, 'Check it.', 'open', ?)""", (line["bill_id"], db.now()))
    after = groups(client.get(URL).json())
    assert after["anomaly"]["cents"] == before["anomaly"]["cents"] + line["cents"]
    assert after["saved"]["cents"] == before["saved"]["cents"] - line["cents"]


def test_settling_a_payment_that_differs_moves_it_to_saved(client):
    statement(client)
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    differs = next(f for f in space["flags"] if f["kind"] == "amount_mismatch")
    before = groups(client.get(URL).json())
    assert client.post(f"/reconcile/flags/{differs['id']}/resolve").status_code == 200
    after = groups(client.get(URL).json())
    moved = abs(differs["amount_cents"])
    assert after["anomaly"]["cents"] == before["anomaly"]["cents"] - moved
    assert after["saved"]["cents"] == before["saved"]["cents"] + moved


def test_a_flagged_bill_is_counted_once(client):
    statement(client)
    data = client.get(URL).json()
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    differs = next(f for f in space["flags"] if f["kind"] == "amount_mismatch")
    assert differs["bill_id"]  # this bill is shown with its payment, in Anomaly
    assert data["other_bills"] == 0
    with db.session() as conn:  # a flagged bill no payment of the month points to is counted on its own
        bill = conn.execute("""select id from bills b where person_id = 'p_a' and bill_date like '2026-11-%'
            and status = 'saved' and not exists (select 1 from matches m where m.bill_id = b.id)
            and id != ?""", (differs["bill_id"],)).fetchone()
        conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                        values ('f_copy', 'duplicate_bill', ?, 'A copy?', 'open', ?)""", (bill["id"], db.now()))
    assert client.get(URL).json()["other_bills"] == 1


def test_a_refund_is_not_a_payment(client):
    statement(client, STATEMENT.read_text(encoding="utf-8").rstrip("\n") + "\n2026-11-25,KROGER #0417 REFUND,20.00\n")
    assert client.get(URL).json()["total_cents"] == 45584


def test_only_people_the_caller_may_see_and_a_real_month(client):
    assert client.get(URL, headers={"X-Caller": "c_3"}).status_code == 403
    assert client.get(URL, headers={"X-Caller": "o_1"}).status_code == 200  # a fund officer reads everyone
    assert client.get("/anomalies?person_id=p_a&month=2026-13").status_code == 422
    assert client.get("/anomalies?person_id=p_a&month=nov").status_code == 422


def a_copy(client):
    """A saved bill of the month marked as a possible copy of another, with its open flag."""
    with db.session() as conn:
        first, second = conn.execute("""select id from bills where person_id = 'p_a' and bill_date like '2026-11-%'
            and status = 'saved' and duplicate_of is null order by id limit 2""").fetchall()
        conn.execute("update bills set duplicate_of = ? where id = ?", (first["id"], second["id"]))
        conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                        values ('f_dup', 'duplicate_bill', ?, 'A copy?', 'open', ?)""", (second["id"], db.now()))
    return second["id"]


def items(body):
    return body["summary"]["flags"]


def test_the_review_lists_each_waiting_item_with_open_and_clear(client):
    statement(client)
    a_copy(client)
    body = client.get("/anomalies/review?person_id=p_a&month=2026-11").json()
    assert body["a2ui"] and body["count"] == len(items(body)) >= 4
    by_what = {i["what"]: [(a["label"], a["do"]) for a in i["actions"]] for i in items(body)}
    assert by_what["Possible copy of another bill"] == [
        ("It is a copy, clear it", "resolve"), ("Not a copy, count it", "not_copy"), ("Open bill", "open")]
    assert by_what["Card payment with no bill"] == [
        ("Scan the bill", "scan"), ("Close without a bill", "resolve"), ("Review", "review")]
    assert ("Open bill", "open") in by_what["Card payment and bill differ a little"]
    copy = next(i for i in items(body) if i["what"] == "Possible copy of another bill")
    opener = copy["actions"][-1]
    assert opener["bill_id"] and opener["person_id"] == "p_a" and opener["bill_date"].startswith("2026-11")


def test_the_review_shows_one_colour_at_a_time(client):
    statement(client)
    url = "/anomalies/review?person_id=p_a&month=2026-11&show="
    no_bill = items(client.get(url + "no_bill").json())
    assert no_bill and {i["what"] for i in no_bill} == {"Card payment with no bill"}
    off = items(client.get(url + "anomaly").json())
    assert off and "Card payment with no bill" not in {i["what"] for i in off}
    assert client.get(url + "everything").status_code == 422


def test_a_reader_can_open_but_not_clear(client):
    statement(client)
    a_copy(client)
    body = client.get("/anomalies/review?person_id=p_a&month=2026-11", headers={"X-Caller": "o_1"}).json()
    assert {a["do"] for i in items(body) for a in i["actions"]} <= {"open", "review"}
    assert client.post("/anomalies/flags/f_dup/not-a-copy", headers={"X-Caller": "o_1"}).status_code == 403


def test_clearing_takes_the_item_off_the_list_and_off_the_count(client):
    statement(client)
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    missing = next(f for f in space["flags"] if f["kind"] == "missing_receipt")
    before = groups(client.get(URL).json())["no_bill"]
    assert before["open"] == before["count"] >= 1
    assert client.post(f"/reconcile/flags/{missing['id']}/resolve").status_code == 200
    after = groups(client.get(URL).json())["no_bill"]
    assert after["count"] == before["count"] and after["open"] == before["open"] - 1  # still no bill, not waiting
    left = items(client.get("/anomalies/review?person_id=p_a&month=2026-11&show=no_bill").json())
    assert all(a["flag_id"] != missing["id"] for i in left for a in i["actions"])


def test_not_a_copy_counts_the_bill_again_once(client):
    bill_id = a_copy(client)
    total = lambda: client.get(URL).json()["total_cents"]  # noqa: E731
    before = total()
    assert client.post("/anomalies/flags/f_dup/not-a-copy", headers={"X-Caller": "c_3"}).status_code == 403
    for _ in range(2):
        assert client.post("/anomalies/flags/f_dup/not-a-copy").status_code == 200
    with db.session() as conn:
        bill = conn.execute("select duplicate_of, total_cents from bills where id = ?", (bill_id,)).fetchone()
        flag = conn.execute("select status from flags where id = 'f_dup'").fetchone()
        review = conn.execute("select reviewer from flag_reviews where flag_id = 'f_dup'").fetchone()
    assert bill["duplicate_of"] is None and flag["status"] == "closed" and review["reviewer"] == "s_1"
    assert total() == before + bill["total_cents"]
    assert client.post("/anomalies/flags/f_missing/not-a-copy").status_code == 404
