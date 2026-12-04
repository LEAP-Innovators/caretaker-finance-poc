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

def test_receipt_added_after_manual_closure_can_still_match(client):
    from tests.test_flows import waiting_line, save_demo_bill

    line, flag = waiting_line()
    assert client.post(f"/reconcile/flags/{flag}/resolve").status_code == 200
    save_demo_bill(client)
    with db.session() as conn:
        assert conn.execute("select method from matches where card_line_id=?", (line,)).fetchone()["method"] == "auto"
        assert conn.execute("select status from flags where id=?", (flag,)).fetchone()["status"] == "closed"
