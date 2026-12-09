"""What a tester found on the live app on 8 Dec, and what the full walk before the merge found, each kept as a check."""
import time

import httpx2

from app import db, graph
from app.summarizer import guards, lookups

from .summarizer.test_chat import C1_PEOPLE
from .test_anomalies import statement
from .test_mcp import running_app

NOV = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
WORKSPACE = "/reconcile/workspace?person_id=p_a&month=2026-11"


def test_a_receipt_count_says_which_months_it_covers(client):
    """The Receipts page showed 12 receipts (November, the month on the page) and the chat said 27 (every month), and
    nothing told the two apart."""
    found = lookups.Ledger(C1_PEOPLE).list_bills("p_a", limit=20)
    with db.session() as conn:
        months = {r["month"]: r["n"] for r in conn.execute(
            """select substr(bill_date, 1, 7) as month, count(*) as n from bills where person_id = 'p_a'
               and status = 'saved' and duplicate_of is null group by substr(bill_date, 1, 7)""").fetchall()}
    assert len(months) > 1 and found["by_month"] == months and sum(months.values()) == found["bill_count"]
    assert found["covers"] == {"first_month": min(months), "last_month": max(months)}
    assert found["count_said"] == (f"{found['bill_count']} receipts from August 2026 to November 2026, "
                                   f"{months['2026-11']} of them in November 2026")
    assert lookups.Ledger(C1_PEOPLE).spend_total("p_a")["covers"] == found["covers"]
    one_month = lookups.Ledger(C1_PEOPLE).list_bills("p_a", limit=20, **NOV)
    assert one_month["covers"] == {"first_month": "2026-11", "last_month": "2026-11"}
    assert one_month["count_said"] == f"{months['2026-11']} receipts in November 2026"
    assert "covers" in guards.RULES and "by_month" in guards.RULES  # the model is told to say the months


def test_a_receipt_is_reconciled_in_the_chat_only_when_the_page_counts_it_so(client):
    """The chat said 11 receipts were reconciled where the Reconciliation page showed 10: a receipt with a transaction
    and an open exception was counted as reconciled."""
    statement(client)
    space = client.get(WORKSPACE).json()
    assert space["matched"] > space["reconciled"]
    states = lookups.Ledger(C1_PEOPLE).list_bills("p_a", limit=20, **NOV)["by_transaction"]
    assert states["reconciled with a transaction"] == space["reconciled"]
    assert states["has a transaction and an open exception"] == space["matched"] - space["reconciled"]


def test_an_exception_on_a_transaction_names_its_merchant_for_the_chat(client):
    """The chat said "a transaction of $52.73 on Nov 15" with no merchant: the look-up gave it none."""
    statement(client)
    on_transactions = [f for f in lookups.Ledger(C1_PEOPLE).open_flags("p_a")["open_flags"] if "card_date" in f]
    assert on_transactions and all(f["card_merchant"] for f in on_transactions)


def test_linked_transactions_come_from_the_records_when_the_graph_cannot_answer(client, monkeypatch):
    """The Reconciliation page said "Linked transactions are unavailable right now" on a database without the graph.
    The records hold the same links."""
    statement(client)
    off = client.get(WORKSPACE).json()
    assert off["graph"] == "off" and off["links_from"] == "records" and len(off["links"]) == off["matched"] > 0
    assert all(link["date"].startswith("2026-11") and link["amount_cents"] < 0 and link["bill_id"] and link["shop"]
               for link in off["links"])
    assert [(link["date"], link["bill_id"]) for link in off["links"]] == sorted(
        (link["date"], link["bill_id"]) for link in off["links"])

    def refuse(*_args, **_kwargs):
        raise graph.GraphOff("graph_unavailable")
    monkeypatch.setenv("GRAPH_NAME", "a_graph_that_is_not_there")
    monkeypatch.setattr(graph, "query", refuse)
    down = client.get(WORKSPACE).json()
    assert down["graph"] == "unavailable" and down["links_from"] == "records" and down["links"] == off["links"]
    page = (db.ROOT / "app/web/reconcile.js").read_text(encoding="utf-8")
    assert "unavailable right now" not in page.split('"Linked transactions"')[1]  # the page no longer says so


def test_mcp_answers_at_its_address_without_the_last_slash(fresh, monkeypatch):
    """/safe/mcp, the address as an agent is usually given it, answered with a redirect to an http:// address under
    the name the app sees behind its gateway, which no client can follow."""
    from app import login
    monkeypatch.setenv("DEMO_SESSION_SECRET", "s" * 32)
    until = str(int(time.time()) + 600)
    signed_in = {login.COOKIE: f"{until}.{login.signature(until)}"}
    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Host": "assist.example.org", "Accept": "application/json, text/event-stream", "X-Caller": "c_1"}
    with running_app() as url:
        root = url.removesuffix("/mcp/")
        for address, tool in ((root + "/mcp", "list_bills"), (root + "/safe/mcp", "ask_policy")):
            assert httpx2.post(address, json=listing, headers=headers).status_code == 401  # not signed in
            reply = httpx2.post(address, json=listing, headers=headers, cookies=signed_in)
            assert reply.status_code == 200, (reply.status_code, reply.headers.get("location"))
            assert tool in reply.text


def test_a_second_choice_names_only_the_receipts_still_free(client):
    """Two $18.00 transactions could each be either Great Clips receipt. After one receipt was picked for the first,
    the second exception still read "could be any of these receipts: Great Clips Nov 10, Great Clips Nov 12"."""
    statement(client)
    choices = [f for f in client.get(WORKSPACE).json()["flags"] if f["kind"] == "choose_match"]
    assert len(choices) == 2 and all(len(f["options"]) == 2 for f in choices)
    first = next(f for f in choices if f["line_date"] == "2026-11-12")
    taken = next(o for o in first["options"] if o["bill_date"] == "2026-11-12")
    assert client.post(f"/reconcile/flags/{first['id']}/choose", json={"bill_id": taken["bill_id"]}).status_code == 200
    left = next(f for f in client.get(WORKSPACE).json()["flags"] if f["kind"] == "choose_match")
    assert [o["bill_date"] for o in left["options"]] == ["2026-11-10"]
    assert "Great Clips receipt from Nov 10" in left["detail"] and "Nov 12" not in left["detail"]
    said = next(f for f in lookups.Ledger(C1_PEOPLE).open_flags("p_a")["open_flags"] if f["detail"] == left["detail"])
    assert said["card_date"] == "2026-11-13"  # the chat reads the same words


def test_a_list_letter_in_round_brackets_after_a_source_number_is_dropped(policies, client, monkeypatch):
    """The haircut answer showed "[1](E)" and "[2](D)": the model marked the list item it read, in round brackets."""
    from app import access, llm
    from app.safe import service
    question = "Can we charge a resident for a haircut?"
    found = {service.cite(s): s["n"] for s in service.search(access.caller("c_1"), question, meaning=False)["sources"]}
    free, extra = found["42 CFR 483.10 (f)(11)(i)"], found["42 CFR 483.10 (f)(11)(ii)"]
    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": f"The facility must not charge a resident for hair and nail hygiene services [{free}](E). The "
                   f"facility may charge for cosmetic and grooming items requested by the resident [{extra}](D)."})
    body = client.post("/safe/ask", json={"question": question}, headers={"X-Caller": "c_1"}).json()
    assert body["by"] == "model" and "(E)" not in body["answer"] and "(D)" not in body["answer"]
    assert f"services [{free}]. The" in body["answer"] and body["answer"].endswith(f"[{extra}].")
    # A section number written after a mark is not a list letter and stays.
    assert service.STRAY_MARK.sub("", "See [1](f)(11)(i) and [2] (E).") == "See [1](f)(11)(i) and [2] (E)."
    assert service.STRAY_MARK.sub("", "told of the charge [4](A)(C).") == "told of the charge [4]."  # two in a row


def test_a_question_the_policies_do_not_cover_gets_no_unrelated_rule(policies, client, monkeypatch):
    """"What is the policy on parking tickets?" was answered with a quoted rule about Medicaid charges: the model said
    the policies do not say, added a line with no source, and the answer fell back to quoting the nearest section."""
    from app import llm
    from app.safe import service
    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "The policies do not say anything about parking tickets. The sources are about charges to a "
                   "resident's funds."})
    body = client.post("/safe/ask", json={"question": "What is the policy on parking tickets?"},
                       headers={"X-Caller": "c_1"}).json()
    assert body["answer"] == service.NOT_COVERED and body["sources"] == [], body
    # Said with source numbers after it, it is still the one plain line: five unrelated sections were listed under it.
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "The policies do not say anything about the dress code for staff. The sources focus on charges to "
                   "residents' funds [1][2][3]."})
    body = client.post("/safe/ask", json={"question": "What is the dress code for staff?"},
                       headers={"X-Caller": "c_1"}).json()
    assert body["answer"] == service.NOT_COVERED and body["sources"] == [], body
    # A claim with no source is still turned down when the model did not say the policies are silent.
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": "Parking tickets are paid by the mayor."})
    body = client.post("/safe/ask", json={"question": "What is the policy on parking tickets?"},
                       headers={"X-Caller": "c_1"}).json()
    assert body["by"] == "words" and "mayor" not in body["answer"]


def test_a_policy_answer_gets_a_second_try_before_one_quoted_rule(policies, client, monkeypatch):
    """On live, 1 haircut question in 15 was answered with one quoted rule in place of the full cited answer: the
    model's first answer failed the citation check (or its call failed once, right after a restart), and nothing
    asked it again."""
    from app import llm
    from app.safe import service
    monkeypatch.setattr(llm, "on", lambda: True)
    question = {"question": "How much petty cash for a Medicaid resident?"}
    good = "No more than $50 for a Medicaid resident. [1]"

    # The first answer makes a claim with no source; the second is right, and is the one shown.
    asked = []

    def unsupported_then_good(messages, **_):
        asked.append(messages)
        return {"content": "Parking tickets are paid by the mayor." if len(asked) == 1 else good}
    monkeypatch.setattr(llm, "chat", unsupported_then_good)
    body = client.post("/safe/ask", json=question).json()
    assert (body["by"], body["answer"], len(asked)) == ("model", good, 2), body
    # The second try is told the first was not shown, and sees it.
    assert asked[1][:2] == asked[0] and "mayor" in asked[1][2]["content"] and asked[1][3]["content"] == service.AGAIN

    # The model's call fails once (a brief fault): asked again, the same question, nothing added.
    calls = []

    def fails_once(messages, **_):
        calls.append(messages)
        if len(calls) == 1:
            raise llm.ModelOff()
        return {"content": good}
    monkeypatch.setattr(llm, "chat", fails_once)
    body = client.post("/safe/ask", json=question).json()
    assert (body["by"], body["answer"], len(calls)) == ("model", good, 2) and calls[1] == calls[0], body

    # Two tries and no more: a model that stays wrong still ends in the quoted rule.
    count = []
    monkeypatch.setattr(llm, "chat", lambda *a, **k: count.append(1) or {"content": "Paid by the mayor."})
    body = client.post("/safe/ask", json=question).json()
    assert body["by"] == "words" and "mayor" not in body["answer"] and len(count) == 2

    # Asked again, the model sometimes gives up ("The policies do not say") on a question its first answer partly
    # answered: "Can the fund pay for gift cards?" lost its quoted gifts rule on live. The rule is quoted, as before.
    replies = iter(["Gift cards are paid by the mayor.", "The policies do not say."])
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": next(replies)})
    body = client.post("/safe/ask", json=question).json()
    assert body["by"] == "words" and body["sources"] and body["answer"] != service.NOT_COVERED, body
    # A failed call is no answer: "the policies do not say" after it is the model's first word, and stands.
    count.clear()

    def fails_then_silent(*_, **__):
        count.append(1)
        if len(count) == 1:
            raise llm.ModelOff()
        return {"content": "The policies do not say."}
    monkeypatch.setattr(llm, "chat", fails_then_silent)
    assert client.post("/safe/ask", json=question).json()["answer"] == service.NOT_COVERED
    monkeypatch.setattr(llm, "chat", lambda *a, **k: count.append(1) or {"content": "Paid by the mayor."})

    # A slow first try is not followed by a second: the person asking has waited long enough.
    count.clear()
    with monkeypatch.context() as slow:
        slow.setattr(service, "AGAIN_WITHIN", -1)  # any first try took longer than this
        assert client.post("/safe/ask", json=question).json()["by"] == "words" and len(count) == 1

    # A good first answer, or "the policies do not say", is not asked again.
    count.clear()
    monkeypatch.setattr(llm, "chat", lambda *a, **k: count.append(1) or {"content": good})
    assert client.post("/safe/ask", json=question).json()["by"] == "model" and len(count) == 1
    count.clear()
    monkeypatch.setattr(llm, "chat", lambda *a, **k: count.append(1) or {"content": "The policies do not say."})
    assert client.post("/safe/ask", json=question).json()["answer"] == service.NOT_COVERED and len(count) == 1


def test_a_transaction_with_no_receipt_is_looked_up_as_an_exception(client):
    """"Which transactions have no receipt?" was answered with the receipts that have no transaction (16 of them): the
    only look-up that named the pair was the one for the reverse question."""
    by_name = {tool.name: tool for tool in lookups.tools(C1_PEOPLE)}
    assert "transaction with no receipt" in by_name["open_flags"].description
    receipts_only = by_name["list_bills"].parameters["properties"]["without_transaction"]["description"]
    assert "open_flags" in receipts_only and "transaction with no receipt" in receipts_only
    assert "transaction with no receipt" in guards.RULES
    statement(client)
    missing = [f for f in lookups.Ledger(C1_PEOPLE).open_flags("p_a")["open_flags"] if "missing receipt" in f["what"]]
    assert sorted((f["card_date"], f["card_payment_cents"], f["card_merchant"]) for f in missing) == [
        ("2026-11-15", 5273, "WAL-MART #5521"), ("2026-11-20", 2310, "CVS/PHARMACY #08812")]
