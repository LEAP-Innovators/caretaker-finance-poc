"""The balance of a resident's funds (app/balances.py): the opening balance the facility gives, plus money in, minus
the transactions imported since. Never a guess when no opening balance is recorded."""
import json
from datetime import date

from app import db, seed_loader
from app.summarizer import lookups
from app.summarizer.turn import Call, Reply

from .summarizer.test_chat import C1_PEOPLE, scripted  # noqa: F401 - the fixture
from .test_anomalies import statement

URL = "/balance?person_id=p_a"


def test_before_any_transactions_the_balance_is_the_opening_balance(client):
    assert client.get(URL).json() == {
        "person_id": "p_a", "opening_cents": 125000, "opening_date": "2026-11-01", "money_in_cents": 0,
        "money_out_cents": 0, "balance_cents": 125000, "transactions": 0, "as_of": "2026-11-01"}


def test_transactions_come_off_the_balance_and_money_in_goes_on(client):
    statement(client)
    space = client.get("/reconcile/workspace?person_id=p_a&month=2026-11").json()
    found = client.get(URL).json()
    assert found["money_out_cents"] == space["card_cents"] > 0 and found["transactions"] == space["lines"]
    assert found["balance_cents"] == 125000 + found["money_in_cents"] - found["money_out_cents"]
    with db.session() as conn:
        last = conn.execute("select max(line_date) as day from card_lines where person_id = 'p_a'").fetchone()["day"]
        statement_id = conn.execute("select statement_id from card_lines where person_id = 'p_a'").fetchone()["statement_id"]
        conn.execute("""insert into card_lines (id, statement_id, person_id, line_date, description, amount_cents)
                        values ('l_in', ?, 'p_a', '2026-11-28', 'DEPOSIT', 6000)""", (statement_id,))
        conn.execute("""insert into card_lines (id, statement_id, person_id, line_date, description, amount_cents)
                        values ('l_old', ?, 'p_a', '2026-10-30', 'BEFORE THE OPENING DAY', -9999)""", (statement_id,))
    after = client.get(URL).json()
    assert found["as_of"] == last and after["as_of"] == "2026-11-28"
    assert after["money_in_cents"] == found["money_in_cents"] + 6000
    assert after["balance_cents"] == found["balance_cents"] + 6000  # what was before the opening day is already in it


def test_only_for_the_callers_residents_and_never_a_guess(client):
    assert client.get(URL, headers={"X-Caller": "c_2"}).status_code == 403  # not their resident
    assert client.get(URL, headers={"X-Caller": "o_1"}).status_code == 200  # the fund officer reads everyone
    with db.session() as conn:
        conn.execute("delete from balances where person_id = 'p_a'")
    missing = client.get(URL)
    assert (missing.status_code, missing.json()["detail"]) == (404, "balance_not_known")
    assert lookups.Ledger(C1_PEOPLE).account_balance("p_a") == {
        "found": "nothing", "note": "No opening balance is recorded for this resident."}


def test_demo_balances_are_added_once_and_a_recorded_one_is_never_changed(client):
    with db.session() as conn:
        assert conn.execute("select count(*) as n from balances").fetchone()["n"] == 10
        conn.execute("update balances set opening_cents = 4200 where person_id = 'p_b'")
        conn.execute("delete from balances where person_id = 'p_c'")
    assert seed_loader.load_balances() == 1  # only the missing one
    assert seed_loader.load_balances() == 0
    with db.session() as conn:
        kept = {r["person_id"]: r["opening_cents"] for r in conn.execute("select * from balances").fetchall()}
    assert kept["p_b"] == 4200 and kept["p_c"] == 61075


def test_the_balance_question_gets_an_answer_its_steps_and_a_picture(client, scripted):  # noqa: F811
    statement(client)
    tools = {t.name: t for t in lookups.tools(C1_PEOPLE, picked="p_a")}
    assert tools["account_balance"].run(person_id="p_d") == {"refused": lookups.PICKED_ONLY}
    assert "account_balance" not in {t.name for t in lookups.tools(C1_PEOPLE, reconciliation=False)}

    def complete(messages, specs):
        if messages[-1]["role"] != "tool":
            return Reply("", [Call("c1", "account_balance", json.dumps({"person_id": "p_a"}))])
        seen = json.loads(messages[-1]["content"])
        return Reply(f"Agnes Ellis has {seen['balance']} left as of {seen['as_of_day']}.")
    scripted["model"] = complete
    reply = client.post("/chat", json={"question": "What is the balance left in Agnes's account?",
                                       "person_id": "p_a"}).json()
    balance = client.get(URL).json()
    assert reply["answer"] == f"Agnes Ellis has ${balance['balance_cents'] / 100:,.2f} left as of {date.fromisoformat(balance['as_of']):%B} {int(balance['as_of'][8:])}, 2026."
    assert [f["cents"] for f in reply["figures"]] == [balance["balance_cents"]]
    assert reply["steps"] == [f"Took the opening balance for Agnes Ellis and the {balance['transactions']} transactions since"]
    assert [t["label"] for t in reply["summary"]["tiles"]] == ["Balance", "Opening balance", "Money out"]
    assert reply["summary"]["tiles"][0]["value"] == f"${balance['balance_cents'] / 100:,.2f}"
