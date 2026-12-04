"""The platform pieces without Docker: permissions, the model gateway client, Temporal refusals, the worker list and
the local .env filler."""
import json

import httpx
import pytest
from temporalio.exceptions import ActivityError, ApplicationError

from app import access, llm, temporal, worker
from scripts import local_env

from .conftest import scan


# Permissions -------------------------------------------------------------------------------------------------------

def test_every_role_names_real_permissions():
    assert set(access.permissions()) == {"receipts:read", "receipts:write", "reconcile:read", "reconcile:write",
                                         "summarizer:ask"}
    assert access.roles()["callers"]["o_1"] == "fund_officer"


def test_unknown_permission_is_a_startup_error():
    with pytest.raises(RuntimeError):
        access.require("receipts:delete")


def test_no_caller_or_an_unknown_one_is_refused(client):
    assert client.get("/bills", headers={"X-Caller": ""}).json()["detail"] == "caller_needed"
    assert client.get("/bills", headers={"X-Caller": "x_9"}).json()["detail"] == "caller_unknown"


def test_a_caretaker_acts_only_for_their_own_people(client):
    as_c1 = {"X-Caller": "c_1"}
    assert scan(client, person_id="p_b").status_code == 200          # the admin may
    reply = client.post("/receipts/scan", headers=as_c1, data={"person_id": "p_b"},
                        files={"photo": ("b.jpg", b"x", "image/jpeg")})
    assert (reply.status_code, reply.json()["detail"]) == (403, "person_not_allowed")
    assert client.get("/bills", headers=as_c1, params={"person_id": "p_b"}).status_code == 403
    everyone = client.get("/bills", headers=as_c1).json()
    assert everyone and {b["person_id"] for b in everyone} <= {"p_a", "p_d", "p_g", "p_j"}


def test_a_fund_officer_reads_everyone_and_changes_nothing(client):
    as_officer = {"X-Caller": "o_1"}
    assert {b["person_id"] for b in client.get("/bills", headers=as_officer).json()} >= {"p_a", "p_b"}
    reply = client.post("/receipts/scan", headers=as_officer, data={"person_id": "p_a"},
                        files={"photo": ("b.jpg", b"x", "image/jpeg")})
    assert (reply.status_code, reply.json()["detail"]) == (403, "not_allowed")
    draft = scan(client).json()
    assert client.post(f"/receipts/{draft['draft_id']}/save", headers=as_officer, json={}).status_code == 403


def test_saving_someone_elses_draft_is_refused(client):
    draft = scan(client, person_id="p_b").json()
    assert client.post(f"/receipts/{draft['draft_id']}/save", headers={"X-Caller": "c_1"}, json={}).status_code == 403


def test_the_category_list_needs_no_caller(client):
    # the page loads it before the person list, so before it knows the caller
    assert client.get("/receipts/categories", headers={"X-Caller": ""}).status_code == 200


def test_health_says_how_work_runs(client):
    assert client.get("/health").json() == {"ok": True, "workflows": "in the app (offline)", "model_gateway": "off",
                                            "graph": "off"}


# Model gateway -----------------------------------------------------------------------------------------------------

@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setenv("LITELLM_URL", "http://gateway.test/")
    monkeypatch.setenv("LITELLM_KEY", "test-key")
    monkeypatch.setenv("MODEL", "poc-model")
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "groceries", "tool_calls": None}}]})
    return sent, httpx.MockTransport(answer)


def test_every_call_goes_to_the_gateway_named_for_langfuse(gateway):
    sent, transport = gateway
    message = llm.chat([{"role": "user", "content": "milk"}], purpose="receipts.category", session="d_1",
                       transport=transport)
    assert message["content"] == "groceries"
    request = sent[0]
    body = json.loads(request.content)
    assert str(request.url) == "http://gateway.test/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    assert body["model"] == "poc-model" and body["temperature"] == 0
    assert body["metadata"]["trace_name"] == "receipts.category"
    assert body["metadata"]["tags"] == ["caretaker-poc", "receipts"] and body["metadata"]["session_id"] == "d_1"


def test_a_gateway_that_fails_means_no_model(gateway, monkeypatch):
    broken = httpx.MockTransport(lambda request: httpx.Response(500, json={"error": "down"}))
    with pytest.raises(llm.ModelOff):
        llm.chat([], purpose="receipts.category", transport=broken)
    monkeypatch.delenv("LITELLM_URL")
    with pytest.raises(llm.ModelOff):
        llm.chat([], purpose="receipts.category")


def test_a_request_the_provider_blocks_is_told_apart_from_a_gateway_that_is_down(gateway):
    blocked = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {
        "message": "litellm.BadRequestError: ResponsibleAIPolicyViolation", "code": "content_filter"}}))
    with pytest.raises(llm.Blocked):
        llm.chat([], purpose="summarizer.answer", transport=blocked)
    assert issubclass(llm.Blocked, llm.ModelOff)  # callers that only know ModelOff still fall back
    other = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {"message": "bad tools"}}))
    with pytest.raises(llm.ModelOff) as off:
        llm.chat([], purpose="summarizer.answer", transport=other)
    assert not isinstance(off.value, llm.Blocked)


# Temporal ----------------------------------------------------------------------------------------------------------

def test_a_refusal_deep_in_a_failed_workflow_is_found():
    inner = temporal.refuse("receipt_image_only", 400)
    assert inner.non_retryable
    outer = ActivityError("activity failed", scheduled_event_id=1, started_event_id=2, identity="w",
                          activity_type="receipts.read_photo", activity_id="1", retry_state=None)
    outer.__cause__ = inner
    found = temporal.refusal(outer)
    assert (found.reason, found.status) == ("receipt_image_only", 400)
    assert temporal.refusal(RuntimeError("x")).reason == "workflow_failed"


def test_a_reader_that_is_down_is_retried():
    assert not temporal.refuse("receipt_reader_unavailable", 503, retry=True).non_retryable


def test_queue_prefix(monkeypatch):
    assert temporal.queue("receipts") == "receipts"
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", "test-1-")
    assert temporal.queue("receipts") == "test-1-receipts"


def test_every_part_in_the_worker_is_complete():
    for part in worker.PARTS:
        assert part.TASK_QUEUE and part.WORKFLOWS and part.ACTIVITIES
    names = [a.__temporal_activity_definition.name for p in worker.PARTS for a in p.ACTIVITIES]
    assert len(names) == len(set(names)) and all("." in n for n in names)


def test_the_workflow_file_imports_nothing_from_the_app():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "app" / "receipts" / "workflows.py").read_text(encoding="utf-8")
    assert "from ." not in text and "import app" not in text


# Local .env --------------------------------------------------------------------------------------------------------

def test_local_env_adds_only_what_is_missing(tmp_path):
    path = tmp_path / ".env"
    path.write_text("\n".join(["AZURE_DI_KEY=mine", "POSTGRES_PASSWORD=x1"]), encoding="utf-8")
    added = local_env.fill(path)
    text = path.read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD" not in added and "POSTGRES_PASSWORD=x1" in text and "AZURE_DI_KEY=mine" in text
    assert "LANGFUSE_SECRET_KEY" in added and "NEO4J_PASSWORD" in added and "TEMPORAL_ADDRESS=localhost:7233" in text
    assert "NEO4J_URI=bolt://localhost:7687" in text and "EMBED_MODEL=poc-embed" in text
    assert local_env.fill(path) == []
