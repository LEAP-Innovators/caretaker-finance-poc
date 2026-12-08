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


def test_a_transaction_already_in_is_never_added_again(client):
    """The same month uploaded again, even as another file or a longer one, adds only what is new (live 8 Dec: the
    demo's transactions were in from the start, and a second upload doubled them to 26)."""
    url = "/reconcile/workspace?person_id=p_a&month=2026-11"
    statement = (db.ROOT / "seed/statements/p_a_2026-11.csv").read_text(encoding="utf-8")
    send = lambda text, name="p_a_2026-11.csv": client.post(  # noqa: E731
        "/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
        files={"file": (name, text.encode(), "text/csv")})
    first = send(statement).json()
    assert (first["lines"], first["already_in"]) == (13, 0)
    before = client.get(url).json()
    # The same 13 under another name, with one new purchase and a second identical one on the same day: both kept.
    longer = statement.rstrip("\n") + "\n2026-11-25,KROGER #0417,-3.00\n2026-11-25,KROGER #0417,-3.00\n"
    again = send(longer, "november.csv").json()
    assert (again["lines"], again["already_in"]) == (2, 13)
    after = client.get(url).json()
    assert after["lines"] == before["lines"] + 2 and after["card_cents"] == before["card_cents"] + 600
    third = send(longer, "november-again.csv").json()
    assert (third["lines"], third["already_in"]) == (0, 15)
    assert client.get(url).json()["lines"] == after["lines"]


def test_a_transaction_kept_with_its_store_number_covered_is_not_added_again(client):
    """Until 8 Dec every long number in a description was covered, the store's too ("CVS/PHARMACY #••••"). Those
    lines are still in the data (and in the backups), so the same month uploaded now, with store numbers left
    readable, must still find them: the demo's first step would otherwise add three of the 13 again."""
    statement = (db.ROOT / "seed/statements/p_a_2026-11.csv").read_text(encoding="utf-8")
    send = lambda: client.post(  # noqa: E731
        "/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
        files={"file": ("p_a_2026-11.csv", statement.encode(), "text/csv")}).json()
    assert send()["lines"] == 13
    old_names = {"SHELL OIL 57442": "SHELL OIL ••••", "CVS/PHARMACY #08812": "CVS/PHARMACY #••••"}
    with db.session() as conn:
        for now, then in old_names.items():
            changed = conn.execute("update card_lines set description=? where person_id='p_a' and description=?",
                                   (then, now))
            assert changed.rowcount >= 1, f"the seed statement no longer has {now}"
    again = send()
    assert (again["lines"], again["already_in"]) == (0, 13)


def test_a_refund_is_not_money_paid_by_card(client):
    url = "/reconcile/workspace?person_id=p_a&month=2026-11"
    statement = (db.ROOT / "seed/statements/p_a_2026-11.csv").read_text(encoding="utf-8").rstrip("\n")
    with_refund = statement + "\n2026-11-25,KROGER #0417 REFUND,20.00\n"
    imported = client.post("/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
                           files={"file": ("p_a_2026-11.csv", with_refund.encode(), "text/csv")})
    assert imported.status_code == 200
    data = client.get(url).json()
    assert data["card_cents"] == 45584  # the $20 coming back is not money out
    assert data["card_cents"] - data["matched_cents"] >= 0


def test_the_evidence_is_company_policy_from_safe_found_without_a_model_call(policies, client, monkeypatch):
    from app.safe import service as safe

    monkeypatch.setattr(safe, "_by_meaning", lambda *_: (_ for _ in ()).throw(AssertionError("no model call")))
    rules = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()["rules"]
    assert rules, "the workspace shows the policy sections on keeping residents' money"
    assert all(r["cite"].startswith(("42 CFR 483.10", "SSA payee guide")) for r in rules)
    assert any("record" in r["text"].casefold() or "accounting" in r["text"].casefold() for r in rules)


def test_the_tables_read_on_every_page_have_indexes(client):
    with db.session() as conn:
        found = {row["indexname"] for row in conn.execute(
            "select indexname from pg_indexes where schemaname = current_schema()")}
    assert {"flags_card_line", "flags_bill", "matches_bill", "card_lines_person_date", "chats_conversation",
            "conversations_caller_person"} <= found


def test_the_chat_matches_a_card_payment_in_the_same_days_as_the_server():
    import re
    from app.reconcile import matching

    chat = (db.ROOT / "app/web/chat.js").read_text(encoding="utf-8")
    days = re.search(r"const MATCH_DAYS = (\d+);", chat)
    assert days and int(days.group(1)) == matching.MATCH_DAYS


def test_receipt_added_after_manual_closure_can_still_match(client):
    from tests.test_flows import waiting_line, save_demo_bill

    line, flag = waiting_line()
    assert client.post(f"/reconcile/flags/{flag}/resolve").status_code == 200
    save_demo_bill(client)
    with db.session() as conn:
        assert conn.execute("select method from matches where card_line_id=?", (line,)).fetchone()["method"] == "auto"
        assert conn.execute("select status from flags where id=?", (flag,)).fetchone()["status"] == "closed"
