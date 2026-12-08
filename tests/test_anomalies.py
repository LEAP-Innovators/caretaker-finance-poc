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
    # No transactions yet, so nothing is reconciled: the receipts with nothing to review are only recorded.
    assert [g["label"] for g in data["groups"]] == ["Recorded", "Exception"]


def test_every_card_payment_is_in_exactly_one_group_and_they_add_up_to_the_card_total(client):
    statement(client)
    data = client.get(URL).json()
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    by_key = groups(data)
    assert data["over"] == "card" and [g["key"] for g in data["groups"]] == ["saved", "anomaly"]
    assert data["total_cents"] == space["card_cents"] == sum(g["cents"] for g in data["groups"])
    assert data["count"] == space["lines"] == sum(g["count"] for g in data["groups"])
    # One meaning of reconciled everywhere: the Detector's green group, Reconciliation's tile and the statement.
    assert (by_key["saved"]["count"], by_key["saved"]["cents"]) == (space["reconciled"], space["reconciled_cents"])
    assert space["reconciled"] < space["matched"]  # a transaction with a receipt and an open exception is not
    family = client.get("/reports/family-statement?person_id=p_a&month=2026-11").json()
    tiles = {t["label"]: t["value"] for t in family["summary"]["tiles"]}
    assert tiles["Transactions reconciled"] == f"{space['reconciled']} of {space['lines']}"
    assert f"{space['reconciled']} of {space['lines']} transactions are reconciled" in family["answer"]
    assert by_key["saved"]["cents"] <= space["matched_cents"]  # a backed payment that looks off is an anomaly
    kinds = {f["kind"] for f in space["flags"]}
    # Nothing goes into the books without a bill: every payment with no bill is in the anomaly colour.
    unbacked = space["card_cents"] - space["matched_cents"]
    assert "missing_receipt" in kinds and by_key["anomaly"]["cents"] >= unbacked > 0
    assert {"choose_match", "amount_mismatch"} & kinds and by_key["anomaly"]["count"] >= 1
    assert data["kinds"] == {k: sum(1 for f in space["flags"] if f["kind"] == k) for k in kinds}
    assert [g["label"] for g in data["groups"]] == ["Reconciled", "Exception"]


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
    assert by_what["Possible duplicate"] == [
        ("Confirm duplicate", "resolve"), ("Not a duplicate, count it", "not_copy"), ("Open receipt", "open")]
    assert by_what["Missing receipt"] == [
        ("Scan the receipt", "scan"), ("Close without a receipt", "resolve"), ("Review", "review")]
    assert ("Open receipt", "open") in by_what["Amount mismatch"]
    copy = next(i for i in items(body) if i["what"] == "Possible duplicate")
    opener = copy["actions"][-1]
    assert opener["bill_id"] and opener["person_id"] == "p_a" and opener["bill_date"].startswith("2026-11")


def test_the_anomaly_colour_lists_missing_bills_too(client):
    statement(client)
    url = "/anomalies/review?person_id=p_a&month=2026-11&show="
    off = items(client.get(url + "anomaly").json())
    assert "Missing receipt" in {i["what"] for i in off} and off == items(client.get(url + "all").json())
    tiles = {t["label"]: t["value"] for t in client.get(url + "anomaly").json()["summary"]["tiles"]}
    assert tiles["Missing receipts"] == str(sum(1 for i in off if i["what"] == "Missing receipt"))
    # A list kept before the two colours (show=no_bill) still opens, with the missing bills only.
    no_bill = items(client.get(url + "no_bill").json())
    assert no_bill and {i["what"] for i in no_bill} == {"Missing receipt"}
    assert client.get(url + "everything").status_code == 422


def test_a_missing_receipt_names_the_merchant_on_the_statement(client):
    """Live, 8 Dec: the chat said "The transaction of $52.73 on Nov 15 has no receipt" and never which merchant; the
    Reconciliation page did. The chat names it too, for exceptions kept before this as well (their words are stored)."""
    statement(client)
    said = [i["detail"] for i in items(client.get("/anomalies/review?person_id=p_a&month=2026-11").json())
            if i["what"] == "Missing receipt"]
    assert ("The WAL-MART #5521 transaction of $52.73 on Nov 15 has no receipt. Upload the receipt if you have it."
            in said), said
    assert all(" transaction of $" in text and not text.startswith("The transaction of") for text in said), said


def test_a_reader_can_open_but_not_clear(client):
    statement(client)
    a_copy(client)
    body = client.get("/anomalies/review?person_id=p_a&month=2026-11", headers={"X-Caller": "o_1"}).json()
    assert {a["do"] for i in items(body) for a in i["actions"]} <= {"open", "review", "bills"}
    assert client.post("/anomalies/flags/f_dup/not-a-copy", headers={"X-Caller": "o_1"}).status_code == 403


def test_clearing_takes_the_item_off_the_list_and_off_the_count(client):
    statement(client)
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    missing = next(f for f in space["flags"] if f["kind"] == "missing_receipt")
    before = groups(client.get(URL).json())["anomaly"]
    assert before["open"] >= 1
    assert client.post(f"/reconcile/flags/{missing['id']}/resolve").status_code == 200
    after = groups(client.get(URL).json())["anomaly"]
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


def test_not_a_copy_matches_the_card_payment_still_waiting_for_that_bill(client):
    statement(client)
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    # The CVS payment (the month has another payment with no receipt, at Walmart: a CVS receipt of the same amount
    # would be offered for it to confirm, never matched by itself).
    missing = next(f for f in space["flags"] if f["kind"] == "missing_receipt" and f["description"].startswith("CVS"))
    with db.session() as conn:  # the missing bill was saved, but marked as a copy of another bill
        other = conn.execute("select id from bills where person_id = 'p_a' limit 1").fetchone()["id"]
        conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents, status,
                        duplicate_of, created_at) values ('b_cvs', 'p_a', 'c_1', 'CVS Pharmacy', ?, ?, 0, 'saved', ?, ?)""",
                     (missing["line_date"], abs(missing["amount_cents"]), other, db.now()))
        conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                        values ('f_cvs', 'duplicate_bill', 'b_cvs', 'A copy?', 'open', ?)""", (db.now(),))
    body = client.post("/anomalies/flags/f_cvs/not-a-copy").json()
    assert [m["card_line_id"] for m in body["matched_card_lines"]] == [missing["card_line_id"]]
    after = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    assert all(f["id"] != missing["id"] for f in after["flags"]) and after["matched"] == space["matched"] + 1


# Spending spikes: Agnes Ellis has three earlier months of bills (seed/history.json); November's medical bills cost
# far more than in a usual month, and nothing else moved that much.
def test_a_category_far_above_a_usual_month_is_a_spike(client):
    spikes = client.get(URL).json()["spikes"]
    assert [(s["category"], s["usual_cents"]) for s in spikes] == [("medical", 2500)]
    assert spikes[0]["cents"] >= 2 * spikes[0]["usual_cents"]


def test_no_spike_without_three_months_to_compare(client):
    assert client.get("/anomalies?person_id=p_b&month=2026-11").json()["spikes"] == []
    assert client.get("/anomalies?person_id=p_a&month=2026-10").json()["spikes"] == []  # only two months before it


def test_a_spike_is_in_the_review_and_can_be_checked_once(client):
    url = "/anomalies/review?person_id=p_a&month=2026-11"
    spike = items(client.get(url).json())[0]
    assert spike["what"] == "Spending variance: Medical"
    assert [(a["label"], a["do"]) for a in spike["actions"]] == [
        ("Mark as reviewed", "clear_spike"), ("Open receipts", "bills")]
    assert all(i["what"] != spike["what"] for i in items(client.get(url + "&show=no_bill").json()))
    check = {"person_id": "p_a", "month": "2026-11", "category": "medical"}
    assert client.post("/anomalies/spikes/clear", json=check, headers={"X-Caller": "o_1"}).status_code == 403
    assert client.post("/anomalies/spikes/clear", json=check).status_code == 200
    assert client.post("/anomalies/spikes/clear", json=check).status_code == 200  # twice is harmless
    assert client.get(URL).json()["spikes"] == []
    assert all(i["what"] != spike["what"] for i in items(client.get(url).json()))
    with db.session() as conn:
        assert conn.execute("select reviewer from spike_reviews").fetchone()["reviewer"] == "s_1"


def test_only_a_real_spike_can_be_checked(client):
    wrong = {"person_id": "p_a", "month": "2026-11", "category": "groceries"}
    assert client.post("/anomalies/spikes/clear", json=wrong).status_code == 404
    other = {"person_id": "p_a", "month": "2026-11", "category": "medical"}
    assert client.post("/anomalies/spikes/clear", json=other, headers={"X-Caller": "c_2"}).status_code in (403, 404)
