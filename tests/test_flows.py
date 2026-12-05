"""Cross-part flows: a saved bill is matched again against card lines waiting for one; the graph payload; embeddings."""
import json
from pathlib import Path

import httpx
import pytest

from app import db, graph, llm, temporal, worker
from app.reconcile import rematch

from .conftest import checked, scan

ROOT = Path(__file__).resolve().parents[1]


def waiting_line(line_date="2026-11-15", amount_cents=-5273, description="WALMART #1234", person="p_a"):
    """A card line from an imported statement that no bill matched yet, with its open missing_receipt flag."""
    with db.session() as conn:
        statement = db.new_id("s")
        conn.execute("insert into statements (id, person_id, month, file_name, imported_at) values (?, ?, ?, ?, ?)",
                     (statement, person, line_date[:7], "card.csv", db.now()))
        line = db.new_id("l")
        conn.execute("""insert into card_lines (id, statement_id, person_id, line_date, description, amount_cents)
                        values (?, ?, ?, ?, ?, ?)""", (line, statement, person, line_date, description, amount_cents))
        flag = db.new_id("f")
        conn.execute("""insert into flags (id, kind, card_line_id, detail, status, created_at)
                        values (?, 'missing_receipt', ?, 'no bill', 'open', ?)""", (flag, line, db.now()))
    return line, flag


def save_demo_bill(client):
    draft = scan(client).json()
    reply = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft))
    assert reply.status_code == 200, reply.text
    return reply.json()


def flag(flag_id):
    with db.session() as conn:
        return conn.execute("select * from flags where id = ?", (flag_id,)).fetchone()


def test_a_saved_bill_matches_the_card_line_waiting_for_it(client):
    line, missing = waiting_line()
    other, other_flag = waiting_line("2026-11-10", -1999, "CVS PHARMACY")  # an older line the bill does not fit
    saved = save_demo_bill(client)
    assert [m["card_line_id"] for m in saved["matched_card_lines"]] == [line]
    assert saved["matched_card_lines"][0]["amount_cents"] == -5273
    assert saved["graph"] == "off"
    with db.session() as conn:
        match = conn.execute("select * from matches where card_line_id = ?", (line,)).fetchone()
    assert (match["bill_id"], match["method"]) == (saved["id"], "auto")
    assert flag(missing)["status"] == "closed"
    assert flag(other_flag)["status"] == "open"  # a line the new bill does not fit is left alone


def test_running_it_again_changes_nothing(client):
    line, _ = waiting_line()
    saved = save_demo_bill(client)
    assert rematch.bill_saved(saved["id"]) == {"matched": [], "flags": []}
    with db.session() as conn:
        assert conn.execute("select count(*) as n from matches").fetchone()["n"] == 1


def test_a_bill_a_little_off_the_card_line_opens_an_amount_mismatch(client):
    line, missing = waiting_line("2026-11-14", -5400, "WALMART")
    saved = save_demo_bill(client)
    assert saved["matched_card_lines"] == []
    [opened] = [f for f in saved["flags"] if f["kind"] == "amount_mismatch"]
    assert opened["bill_id"] == saved["id"] and opened["card_line_id"] == line
    assert "$54.00" in opened["detail"] and "$52.73" in opened["detail"] and "b_" not in opened["detail"]
    assert flag(missing)["status"] == "closed"


def test_two_bills_that_fit_ask_a_person_to_choose(client):
    line, missing = waiting_line()
    with db.session() as conn:  # a bill with the same total, saved before the line came in
        conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, status, created_at)
                        values ('b_same', 'p_a', 'c_1', 'Walmart', '2026-11-13', 5273, 'saved', ?)""", (db.now(),))
    saved = save_demo_bill(client)
    [opened] = [f for f in saved["flags"] if f["kind"] == "choose_match"]
    assert opened["card_line_id"] == line and "Pick the right one" in opened["detail"]
    assert saved["matched_card_lines"] == [] and flag(missing)["status"] == "closed"


def test_another_persons_card_lines_are_never_touched(client):
    _, missing = waiting_line(person="p_b")
    save_demo_bill(client)
    assert flag(missing)["status"] == "open"


def test_the_bill_is_saved_even_when_the_flow_fails(client, monkeypatch):
    def broken(bill_id):
        raise RuntimeError("down")
    monkeypatch.setattr(rematch, "bill_saved", broken)
    saved = save_demo_bill(client)
    assert saved["status"] == "saved" and saved["graph"] == "behind" and saved["matched_card_lines"] == []
    assert saved["id"] in [b["id"] for b in client.get("/bills", params={"person_id": "p_a"}).json()]


def pending(bill_id):
    with db.session() as conn:
        return conn.execute("select * from pending_work where bill_id = ?", (bill_id,)).fetchone()


def test_a_saved_bill_keeps_its_follow_up_work_until_it_is_done(client):
    saved = save_demo_bill(client)
    row = pending(saved["id"])
    assert row["kind"] == "bill_saved" and row["done_at"] is not None and row["tries"] == 1


def test_follow_up_work_that_failed_is_kept_and_done_on_the_next_catch_up(client, monkeypatch):
    import asyncio
    from app.flows import service as flows
    line, line_flag = waiting_line()
    real = rematch.bill_saved

    def broken(bill_id):
        raise RuntimeError("down")

    monkeypatch.setattr(rematch, "bill_saved", broken)
    saved = save_demo_bill(client)
    row = pending(saved["id"])
    assert row["done_at"] is None and row["tries"] == 1 and row["last_error"] == "RuntimeError"
    assert flag(line_flag)["status"] == "open"  # nothing matched yet, but the work is not lost

    monkeypatch.setattr(rematch, "bill_saved", real)
    assert asyncio.run(flows.catch_up()) == 1
    assert pending(saved["id"])["done_at"] is not None and flag(line_flag)["status"] == "closed"
    assert asyncio.run(flows.catch_up()) == 0  # done work is never run again


def test_a_bill_and_its_follow_up_work_are_written_together(client, monkeypatch):
    from app.receipts import service
    draft = scan(client).json()

    def no_room(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(service, "_follow_up", no_room)
    with pytest.raises(RuntimeError):
        service.save(draft["draft_id"], checked(draft))
    with db.session() as conn:  # neither the bill nor its work: the draft can be saved again
        assert conn.execute("select saved_bill_id from drafts where id = ?", (draft["draft_id"],)).fetchone()[
            "saved_bill_id"] is None
        assert conn.execute("select count(*) as n from pending_work").fetchone()["n"] == 0


# Graph payload -----------------------------------------------------------------------------------------------------

def test_the_graph_holds_one_persons_part_with_links(client):
    line, _ = waiting_line()
    saved = save_demo_bill(client)
    with db.session() as conn:
        everyone, one = graph.rows(conn), graph.rows(conn, "p_a")
    assert len(everyone["people"]) == 10 and [p["id"] for p in one["people"]] == ["p_a"]
    assert {b["person_id"] for b in one["bills"]} == {"p_a"}
    bill = next(b for b in one["bills"] if b["id"] == saved["id"])
    assert bill["month"] == "2026-11" and bill["shop_key"] == "walmart"
    assert [l["shop_key"] for l in one["lines"]] == ["walmart"]  # the card line and the bill reach the same shop
    assert one["matches"] == [{"card_line_id": line, "bill_id": saved["id"], "method": "auto"}]
    assert {f["card_line_id"] for f in one["flags"]} == {line}
    assert one["caretakers"] == [{"id": "c_1", "name": next(p["caretaker"] for p in one["people"])}]
    assert all(kind in one for kind, _ in graph.WRITES)


def test_no_graph_set_up_means_graph_off(monkeypatch):
    monkeypatch.delenv("NEO4J_URI", raising=False)
    assert not graph.on()
    with pytest.raises(graph.GraphOff) as off:
        graph.sync()
    assert off.value.reason == "graph_off"


def test_a_sync_reads_the_database_only_once_it_may_write(client, monkeypatch):
    seen = []
    real = graph.rows
    monkeypatch.setattr(graph, "rows", lambda conn, person_id=None: seen.append(graph._one_sync.locked())
                        or real(conn, person_id))

    def down():
        raise graph.GraphOff("graph_unavailable")
    monkeypatch.setattr(graph, "driver", down)
    monkeypatch.setenv("NEO4J_URI", "bolt://localhost:1")
    with pytest.raises(graph.GraphOff):
        graph.sync("p_a")
    assert seen == [True] and not graph._one_sync.locked()


def test_every_graph_query_keeps_to_the_callers_people(monkeypatch):
    monkeypatch.setenv("NEO4J_URI", "bolt://localhost:1")
    with pytest.raises(ValueError):
        graph.query("MATCH (b:Bill) RETURN b", people=None)


def test_a_graph_that_did_not_answer_is_not_waited_on_again_for_a_while(monkeypatch):
    from neo4j.exceptions import ServiceUnavailable

    monkeypatch.setenv("NEO4J_URI", "bolt://localhost:1")
    monkeypatch.setattr(graph, "_resting_until", 0.0)
    tried = []

    class Down:
        def session(self, **_):
            tried.append(1)
            raise ServiceUnavailable("no graph")

    monkeypatch.setattr(graph, "driver", lambda: Down())
    for _ in range(3):
        with pytest.raises(graph.GraphOff):
            graph.query("MATCH (p:Person) WHERE p.id IN $people RETURN p", people=frozenset({"p_a"}))
    assert tried == [1]  # one wait, then the page's figures come straight back without the graph
    monkeypatch.setattr(graph, "_resting_until", 0.0)
    with pytest.raises(graph.GraphOff):
        graph.query("MATCH (p:Person) WHERE p.id IN $people RETURN p", people=frozenset({"p_a"}))
    assert tried == [1, 1]  # tried again once the rest is over


# Embeddings --------------------------------------------------------------------------------------------------------

def test_embeddings_go_through_the_gateway_in_order(monkeypatch):
    monkeypatch.setenv("LITELLM_URL", "http://gateway.test")
    monkeypatch.setenv("MODEL", "poc-model")
    monkeypatch.setenv("EMBED_MODEL", "poc-embed")
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"index": 1, "embedding": [0.0, 1.0]},
                                                  {"index": 0, "embedding": [1.0, 0.0]}]})
    vectors = llm.embed(["rule one", "rule two"], purpose="summarizer.index", transport=httpx.MockTransport(answer))
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert sent[0]["model"] == "poc-embed" and sent[0]["metadata"]["trace_name"] == "summarizer.index"
    with pytest.raises(ValueError):
        llm.embed([""], purpose="summarizer.index")
    monkeypatch.delenv("EMBED_MODEL")
    with pytest.raises(llm.ModelOff):
        llm.embed(["x"], purpose="summarizer.index")


# Temporal parts ----------------------------------------------------------------------------------------------------

def test_every_workflow_file_imports_nothing_from_the_app():
    for path in (ROOT / "app").rglob("workflows.py"):
        text = path.read_text(encoding="utf-8")
        assert "from ." not in text and "import app" not in text, path


def test_the_flows_part_and_the_receipts_nexus_operation_are_on_the_worker():
    from app.flows import steps as flows_steps
    from app.receipts import steps as receipts_steps
    assert flows_steps in worker.PARTS and receipts_steps in worker.PARTS
    assert receipts_steps.NEXUS and receipts_steps.NEXUS_ENDPOINT == "caretaker-receipts"


def test_a_nexus_endpoint_name_carries_the_test_prefix(monkeypatch):
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", "test-1-")
    assert temporal.endpoint("caretaker-receipts") == "test-1-caretaker-receipts"
