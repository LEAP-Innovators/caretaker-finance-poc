"""The real platform: a scan runs as a Temporal workflow, a model call goes through LiteLLM and lands in Langfuse.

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

from app import env, llm

from .conftest import DEMO_PHOTO, ROOT, scan


def up(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


temporal_up = pytest.mark.skipif(not up(7233), reason="Temporal is not running (docker compose up -d)")
gateway_up = pytest.mark.skipif(not (up(4000) and up(3100)), reason="LiteLLM and Langfuse are not running")


@pytest.fixture
def live(tmp_path, monkeypatch):
    cache = tmp_path / "drafts"
    shutil.copytree(ROOT / "seed" / "drafts", cache)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "poc.db"))
    monkeypatch.setenv("PHOTO_DIR", str(tmp_path / "photos"))
    monkeypatch.setenv("DRAFT_CACHE", str(cache))
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("TEMPORAL_ADDRESS", "localhost:7233")
    monkeypatch.setenv("TEMPORAL_NAMESPACE", "default")  # test runs stay out of the demo namespace
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", f"test-{uuid.uuid4().hex[:8]}-")
    for name in ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY", "MODEL", "LITELLM_URL", "WORKER_IN_APP"):
        monkeypatch.delenv(name, raising=False)
    from app.main import app
    with TestClient(app, headers={"X-Caller": "c_1"}) as client:
        yield client


async def history(workflow_id: str) -> tuple[str, list[str]]:
    from temporalio.client import Client
    client = await Client.connect("localhost:7233", namespace="default")
    handle = client.get_workflow_handle(workflow_id)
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
