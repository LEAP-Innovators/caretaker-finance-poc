from app import db


def test_review_records_decision_without_inventing_receipt(client):
    url = "/reconcile/workspace?person_id=p_a&month=2026-11"
    statement = db.ROOT / "seed/statements/p_a_2026-11.csv"
    imported = client.post("/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
                           files={"file": (statement.name, statement.read_bytes(), "text/csv")})
    assert imported.status_code == 200
    data = client.get(url).json()
    for kind in ("missing_receipt", "amount_mismatch"):
        flag = next(f for f in data["flags"] if f["kind"] == kind)
        endpoint = f"/reconcile/flags/{flag['id']}/resolve"
        for caller in ("c_3", "o_1"):
            assert client.post(endpoint, headers={"X-Caller": caller}).status_code == 403
        for _ in range(2):
            assert client.post(endpoint).status_code == 200
        after = client.get(url).json()
        assert after["matched"] == data["matched"] + (kind == "amount_mismatch")
        assert len(after["flags"]) == len(data["flags"]) - 1
        with db.session() as conn:
            review = conn.execute("select * from flag_reviews where flag_id=?", (flag["id"],)).fetchone()
            assert review["reviewer"] == "s_1" and review["reviewed_at"]
        data = after
    ambiguous = next(f for f in data["flags"] if f["kind"] == "choose_match")
    assert client.post(f"/reconcile/flags/{ambiguous['id']}/resolve").status_code == 409

def test_the_workspace_says_how_much_card_money_a_bill_backs(client):
    url = "/reconcile/workspace?person_id=p_a&month=2026-11"
    empty = client.get(url).json()
    assert (empty["card_cents"], empty["matched_cents"]) == (0, 0)  # no statement yet: nothing on the card
    statement = db.ROOT / "seed/statements/p_a_2026-11.csv"
    client.post("/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
                files={"file": (statement.name, statement.read_bytes(), "text/csv")})
    data = client.get(url).json()
    with db.session() as conn:
        lines = conn.execute("""select abs(amount_cents) as cents, exists (select 1 from matches m
                                where m.card_line_id = l.id) as matched from card_lines l
                                where person_id = 'p_a' and line_date like '2026-11-%'""").fetchall()
    assert data["card_cents"] == sum(l["cents"] for l in lines) == 45584
    assert data["matched_cents"] == sum(l["cents"] for l in lines if l["matched"])
    assert 0 < data["matched_cents"] < data["card_cents"]


def test_receipt_added_after_manual_closure_can_still_match(client):
    from tests.test_flows import waiting_line, save_demo_bill

    line, flag = waiting_line()
    assert client.post(f"/reconcile/flags/{flag}/resolve").status_code == 200
    save_demo_bill(client)
    with db.session() as conn:
        assert conn.execute("select method from matches where card_line_id=?", (line,)).fetchone()["method"] == "auto"
        assert conn.execute("select status from flags where id=?", (flag,)).fetchone()["status"] == "closed"
