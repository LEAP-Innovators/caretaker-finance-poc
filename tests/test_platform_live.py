"""The real platform: a scan runs as a Temporal workflow, a model call goes through LiteLLM and lands in Langfuse, a
saved bill flows into matching and the Neo4j graph, and an agent's scan crosses the receipts Nexus endpoint.

Runs only when docker compose is up on this machine (skipped otherwise). Uses its own namespace and task queue, so a running app is
never handed this test's work.
"""
import os
import shutil
import socket
import time
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, env, graph, llm, temporal
from app.summarizer.guards import off_topic

from .conftest import DEMO_PHOTO, MODEL_DIRECT, ROOT, checked, scan
from .test_flows import waiting_line
from .test_mcp import call, running_app


def up(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


temporal_up = pytest.mark.skipif(not up(7233), reason="Temporal is not running (docker compose up -d)")
gateway_up = pytest.mark.skipif(not (up(4000) and up(3100)), reason="LiteLLM and Langfuse are not running")
neo4j_up = pytest.mark.skipif(not up(7687), reason="Neo4j is not running")


def dotenv(name: str) -> str:
    """One value from this machine's .env (never printed)."""
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip()
    return ""


@pytest.fixture
def live_graph(monkeypatch):
    """The real Neo4j for the app under test. Ask for it before `live`."""
    monkeypatch.setenv("NEO4J_URI", "bolt://localhost:7687")
    monkeypatch.setenv("NEO4J_USER", "neo4j")
    monkeypatch.setenv("NEO4J_PASSWORD", dotenv("NEO4J_PASSWORD"))
    yield
    graph.forget()


def drop_nodes(ids: list[str]) -> None:
    """Takes a test's own nodes (and their items) out of the graph again."""
    with graph.driver().session() as session:
        session.run("""MATCH (n) WHERE n.id IN $ids OPTIONAL MATCH (n)-[:HAS_ITEM]->(i:Item)
                       DETACH DELETE i, n""", ids=ids).consume()


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    cache = tmp_path / "drafts"
    shutil.copytree(ROOT / "seed" / "drafts", cache)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "poc.db"))
    monkeypatch.setenv("PHOTO_DIR", str(tmp_path / "photos"))
    monkeypatch.setenv("DRAFT_CACHE", str(cache))
    monkeypatch.setenv("READ_CACHE", str(tmp_path / "reads"))
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("TEMPORAL_ADDRESS", "localhost:7233")
    monkeypatch.setenv("TEMPORAL_NAMESPACE", "default")  # test runs stay out of the demo namespace
    prefix = f"test-{uuid.uuid4().hex[:8]}-"
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", prefix)
    for name in ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY", "MODEL", "LITELLM_URL", "WORKER_IN_APP", *MODEL_DIRECT,
                 "TEMPORAL_API_KEY", "TEMPORAL_TLS", "TEMPORAL_TLS_CA", "TEMPORAL_TLS_CERT", "TEMPORAL_TLS_KEY",
                 "TEMPORAL_TLS_SERVER_NAME", "TEMPORAL_MAKE_ENDPOINTS"):
        monkeypatch.delenv(name, raising=False)
    if "NEO4J_PASSWORD" not in os.environ:  # no live_graph asked for
        monkeypatch.delenv("NEO4J_URI", raising=False)
    yield
    import asyncio
    asyncio.run(drop_endpoints(prefix))


@pytest.fixture
def live(live_env):
    from app.main import app
    with TestClient(app, headers={"X-Caller": "c_1"}) as client:
        yield client


async def drop_endpoints(prefix: str) -> None:
    """Nexus endpoints belong to the whole server: a test takes its own away again."""
    from temporalio.api.operatorservice.v1 import DeleteNexusEndpointRequest, ListNexusEndpointsRequest
    from temporalio.client import Client
    client = await Client.connect("localhost:7233", namespace="default")
    found = await client.operator_service.list_nexus_endpoints(ListNexusEndpointsRequest(page_size=100))
    for endpoint in found.endpoints:
        if endpoint.spec.name.startswith(prefix):
            await client.operator_service.delete_nexus_endpoint(
                DeleteNexusEndpointRequest(id=endpoint.id, version=endpoint.version))


async def events(workflow_id: str) -> tuple[str, list[str]]:
    """The workflow's status and the kinds of event in its history."""
    from temporalio.client import Client
    client = await Client.connect("localhost:7233", namespace="default")
    handle = client.get_workflow_handle(temporal.scope() + workflow_id)  # the app keeps each run under its scope
    described = await handle.describe()
    kinds = [e.WhichOneof("attributes") async for e in handle.fetch_history_events()]
    return described.status.name, kinds


async def history(workflow_id: str) -> tuple[str, list[str]]:
    from temporalio.client import Client
    client = await Client.connect("localhost:7233", namespace="default")
    handle = client.get_workflow_handle(temporal.scope() + workflow_id)  # the app keeps each run under its scope
    described = await handle.describe()
    steps = [e.activity_task_scheduled_event_attributes.activity_type.name
             async for e in handle.fetch_history_events() if e.HasField("activity_task_scheduled_event_attributes")]
    return described.status.name, steps


@temporal_up
def test_a_scan_runs_as_a_workflow(live):
    reply = scan(live)
    assert reply.status_code == 200, reply.text
    draft = reply.json()
    assert (draft["shop"], draft["total_cents"], draft["bill_date"]) == ("Walmart", 5273, "2026-11-14")
    import asyncio
    status, steps = asyncio.run(history(f"receipts-scan-{draft['draft_id']}"))
    assert status == "COMPLETED"
    assert steps == ["receipts.read_photo", "receipts.make_draft"]
    saved = live.post(f"/receipts/{draft['draft_id']}/save",
                      json={**{k: draft[k] for k in ("shop", "bill_date", "total_cents", "tax_cents")},
                            "items": [{**i, "category": i["category"] or "groceries"} for i in draft["items"]]})
    assert saved.status_code == 200, saved.text


@temporal_up
def test_a_refusal_inside_the_workflow_comes_back_as_the_same_answer(live):
    reply = scan(live, photo=b"not a photo")
    assert reply.status_code == 400
    assert reply.json()["detail"] == "receipt_image_only"


@temporal_up
def test_permissions_hold_on_the_workflow_path(live):
    assert scan(live, person_id="p_b").status_code == 403  # c_1 does not look after p_b
    assert live.post("/receipts/scan", headers={"X-Caller": "o_1"}, data={"person_id": "p_a"},
                     files={"photo": ("b.jpg", DEMO_PHOTO.read_bytes(), "image/jpeg")}).status_code == 403


@gateway_up
def test_a_model_call_goes_through_the_gateway_and_is_traced(monkeypatch, tmp_path):
    monkeypatch.setenv("ENV_FILE", str(ROOT / ".env"))
    for name in ("LITELLM_URL", "LITELLM_KEY", "MODEL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    env.load()
    session = f"test-{uuid.uuid4().hex[:8]}"
    message = llm.chat([{"role": "user", "content": "Category for milk?"}], purpose="receipts.category",
                       model="poc-check", session=session)
    assert message["content"] == "groceries"
    auth = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"])
    for _ in range(30):
        found = httpx.get("http://localhost:3100/api/public/v2/observations", auth=auth,
                          params={"limit": 50}).json()["data"]
        mine = [o for o in found if o.get("sessionId") == session]
        if mine:
            assert mine[0]["name"] == "receipts.category" and mine[0]["level"] == "DEFAULT"
            return
        time.sleep(1)
    pytest.fail("the call never reached Langfuse")


@temporal_up
@neo4j_up
def test_a_saved_bill_flows_into_matching_and_the_graph(live_graph, live):
    import asyncio
    line, missing = waiting_line()
    draft = scan(live).json()
    saved = live.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft)).json()
    try:
        assert [m["card_line_id"] for m in saved["matched_card_lines"]] == [line]
        assert saved["graph"] == "synced"
        status, steps = asyncio.run(history(f"bill-saved-{saved['id']}"))
        assert status == "COMPLETED" and steps == ["reconcile.rematch_bill", "graph.sync"]
        found = graph.query("""MATCH (p:Person {id: 'p_a'})-[:PAID]->(l:CardLine {id: $line})-[:MATCHES]->(b:Bill)
                               -[:AT]->(s:Shop) WHERE $people IS NULL OR p.id IN $people
                               RETURN b.id AS bill, b.total_cents AS total, s.key AS shop""",
                            people=frozenset({"p_a"}), line=line)
        assert found == [{"bill": saved["id"], "total": 5273, "shop": "walmart"}]
        closed = graph.query("""MATCH (f:Flag {id: $flag})-[:ON]->(:CardLine)<-[:PAID]-(p:Person)
                                WHERE $people IS NULL OR p.id IN $people RETURN f.status AS status""",
                             people=None, flag=missing)
        assert closed == [{"status": "closed"}]
    finally:
        drop_nodes([saved["id"], line, missing])


@temporal_up
def test_an_agent_scan_crosses_the_receipts_nexus_endpoint(live_env):
    import asyncio
    import base64
    photo = base64.b64encode(DEMO_PHOTO.read_bytes()).decode()
    with running_app() as url:
        draft = call(url, "c_1", "scan_bill", person_id="p_a", photo_base64=photo).structured_content
    assert (draft["shop"], draft["total_cents"], draft["bill_date"]) == ("Walmart", 5273, "2026-11-14")
    status, kinds = asyncio.run(events(f"nexus-scan-{draft['draft_id']}"))
    assert status == "COMPLETED"
    assert "nexus_operation_scheduled_event_attributes" in kinds
    assert "nexus_operation_completed_event_attributes" in kinds
    status, steps = asyncio.run(history(f"receipts-scan-{draft['draft_id']}"))
    assert status == "COMPLETED" and steps == ["receipts.read_photo", "receipts.make_draft"]


@temporal_up
@gateway_up
def test_a_question_runs_as_a_workflow_through_the_gateway_into_langfuse(live_env, monkeypatch):
    import asyncio
    monkeypatch.setenv("LITELLM_URL", "http://localhost:4000")
    monkeypatch.setenv("LITELLM_KEY", dotenv("LITELLM_KEY"))
    monkeypatch.setenv("MODEL", "poc-check")  # the gateway's own fixed answer: no provider, no key
    from app.main import app
    with TestClient(app, headers={"X-Caller": "c_1"}) as client:
        reply = client.post("/chat", json={"question": "What is milk?", "person_id": "p_a"})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    # The fixed model answers "groceries" without a look-up, so the guardrail gives the off-topic line.
    assert body["answer"] == off_topic("Agnes Ellis") and body["figures"] == [] and body["bills"] == []
    status, steps = asyncio.run(history(f"chat-{body['chat_id']}"))
    assert status == "COMPLETED" and steps == ["summarizer.answer"]
    auth = (dotenv("LANGFUSE_PUBLIC_KEY"), dotenv("LANGFUSE_SECRET_KEY"))
    for _ in range(30):
        found = httpx.get("http://localhost:3100/api/public/v2/observations", auth=auth, params={"limit": 50}).json()["data"]
        mine = [o for o in found if o.get("sessionId") == body["conversation_id"]]  # grouped per conversation
        if mine:
            assert mine[0]["name"] == "summarizer.answer"
            return
        time.sleep(1)
    pytest.fail("the chat's model call never reached Langfuse")


@neo4j_up
def test_a_full_sync_removes_what_the_database_no_longer_has(client, live_graph):
    """After data/ is reset, the graph must not keep old flags, card payments or bills: the chat reads them."""
    stale = ["b_stale_graph_test", "l_stale_graph_test", "f_stale_graph_test", "i_stale_graph_test"]
    with graph.driver().session() as session:
        session.run("""MERGE (p:Person {id: 'p_a'})
                       MERGE (b:Bill {id: $b}) MERGE (p)-[:HAS_BILL]->(b)
                       MERGE (i:Item {id: $i}) MERGE (b)-[:HAS_ITEM]->(i)
                       MERGE (l:CardLine {id: $l}) MERGE (p)-[:PAID]->(l)
                       MERGE (f:Flag {id: $f}) SET f.status = 'open', f.kind = 'missing_receipt' MERGE (f)-[:ON]->(l)
                       MERGE (l)-[:MATCHES]->(b)""",
                    b=stale[0], l=stale[1], f=stale[2], i=stale[3]).consume()
    try:
        graph.sync("p_a")  # one resident's sync only adds: it never removes
        assert len(graph.query("MATCH (n) WHERE n.id IN $ids AND ($people IS NULL OR true) RETURN n.id AS id",
                               people=None, ids=stale)) == 4
        written = graph.sync()
        left = graph.query("MATCH (n) WHERE n.id IN $ids AND ($people IS NULL OR true) RETURN n.id AS id",
                           people=None, ids=stale)
        assert left == [] and written["people"] == 10
        bills = graph.query("""MATCH (p:Person)-[:HAS_BILL]->(b:Bill) WHERE $people IS NULL OR p.id IN $people
                               RETURN count(b) AS n""", people=None)
        with db.session() as conn:
            saved = conn.execute("select count(*) as n from bills where status = 'saved'").fetchone()["n"]
        assert bills == [{"n": saved}]
    finally:
        drop_nodes(stale)
