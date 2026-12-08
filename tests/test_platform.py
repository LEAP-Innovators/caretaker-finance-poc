"""The platform pieces without Docker: permissions, the model gateway client, Temporal refusals, the worker list and
the local .env filler."""
import json

import httpx
import pytest
from temporalio.exceptions import ActivityError, ApplicationError

from app import access, llm, temporal, worker
from scripts import local_env

from .conftest import MODEL_DIRECT, scan


# Permissions -------------------------------------------------------------------------------------------------------

def test_every_role_names_real_permissions():
    assert set(access.permissions()) == {"receipts:read", "receipts:write", "reconcile:read", "reconcile:write",
                                         "summarizer:ask", "safe:read", "safe:manage"}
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
    assert client.get("/health").json() == {"ok": True, "workflows": "in the app (offline)", "model": "off",
                                            "graph": "off", "search": "off", "tracing": "off",
                                            "policies": "local", "photos": "this machine"}


# Model gateway -----------------------------------------------------------------------------------------------------

@pytest.fixture
def gateway(monkeypatch):
    for name in MODEL_DIRECT:
        monkeypatch.delenv(name, raising=False)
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


# Straight to Azure OpenAI (the hosted app: no gateway beside it) ----------------------------------------------------

@pytest.fixture
def azure(monkeypatch):
    for name in ("LITELLM_URL", "LITELLM_KEY", "MODEL", "EMBED_MODEL", "UPSTREAM_API_VERSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("UPSTREAM_API_BASE", "https://resource.test/")
    monkeypatch.setenv("UPSTREAM_API_KEY", "azure-test-key")
    monkeypatch.setenv("UPSTREAM_MODEL", "azure/chat-dep")
    monkeypatch.setenv("UPSTREAM_EMBED_MODEL", "azure/embed-dep")
    sent = []

    def answer(request):
        sent.append(request)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 1, "embedding": [0.2]}, {"index": 0, "embedding": [0.1]}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "groceries", "tool_calls": None}}]})
    return sent, httpx.MockTransport(answer)


def test_without_a_gateway_calls_go_straight_to_the_azure_deployment(azure):
    sent, transport = azure
    assert (llm.on(), llm.route()) == (True, "azure")
    message = llm.chat([{"role": "user", "content": "milk"}], purpose="receipts.category", session="d_1",
                       tools=[{"type": "function"}], transport=transport)
    assert message["content"] == "groceries"
    request = sent[0]
    assert str(request.url) == ("https://resource.test/openai/deployments/chat-dep/chat/completions"
                                f"?api-version={llm.AZURE_API_VERSION}")
    assert request.headers["api-key"] == "azure-test-key" and "Authorization" not in request.headers
    body = json.loads(request.content)
    assert "model" not in body and "metadata" not in body  # gateway-only fields: Azure would refuse them
    assert body["temperature"] == 0 and body["tools"] == [{"type": "function"}]


def test_vectors_come_from_the_embedding_deployment_in_order(azure):
    sent, transport = azure
    assert llm.embed(["a", "b"], purpose="summarizer.graph", transport=transport) == [[0.1], [0.2]]
    assert sent[0].url.path == "/openai/deployments/embed-dep/embeddings"
    assert "model" not in json.loads(sent[0].content)


def test_the_api_version_can_be_set(azure, monkeypatch):
    sent, transport = azure
    monkeypatch.setenv("UPSTREAM_API_VERSION", "2025-01-01-preview")
    llm.chat([], purpose="receipts.category", transport=transport)
    assert sent[0].url.params["api-version"] == "2025-01-01-preview"


def test_azure_blocking_a_request_is_told_apart_and_failures_mean_no_model(azure):
    blocked = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {
        "code": "content_filter", "message": "The response was filtered"}}))
    with pytest.raises(llm.Blocked):
        llm.chat([], purpose="summarizer.answer", transport=blocked)
    down = httpx.MockTransport(lambda request: httpx.Response(401, json={"error": {"code": "401"}}))
    with pytest.raises(llm.ModelOff) as off:
        llm.chat([], purpose="summarizer.answer", transport=down)
    assert not isinstance(off.value, llm.Blocked)


@pytest.mark.parametrize("change", [
    {"UPSTREAM_API_KEY": ""}, {"UPSTREAM_API_BASE": ""}, {"UPSTREAM_MODEL": "chat-dep"},  # not azure/<deployment>
])
def test_azure_needs_its_address_key_and_deployment(azure, monkeypatch, change):
    for name, value in change.items():
        monkeypatch.setenv(name, value)
    assert (llm.on(), llm.route()) == (False, "off")
    with pytest.raises(llm.ModelOff):
        llm.chat([], purpose="receipts.category", transport=azure[1])


def test_no_embedding_deployment_means_no_vectors_but_chat_still_works(azure, monkeypatch):
    monkeypatch.delenv("UPSTREAM_EMBED_MODEL")
    with pytest.raises(llm.ModelOff):
        llm.embed(["a"], purpose="summarizer.graph", transport=azure[1])
    assert llm.chat([], purpose="receipts.category", transport=azure[1])["content"] == "groceries"


def test_a_gateway_when_set_wins_and_the_fixed_check_answer_is_gateway_only(azure, monkeypatch):
    sent, transport = azure
    with pytest.raises(llm.ModelOff):
        llm.chat([], purpose="receipts.category", model="poc-check", transport=transport)
    assert sent == []
    monkeypatch.setenv("LITELLM_URL", "http://gateway.test")
    monkeypatch.setenv("MODEL", "poc-model")
    assert llm.route() == "gateway"
    llm.chat([], purpose="receipts.category", transport=transport)
    assert str(sent[0].url) == "http://gateway.test/chat/completions"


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
    path.write_text("\n".join(["SAMPLE_KEY=mine", "POSTGRES_PASSWORD=x1"]), encoding="utf-8")
    added = local_env.fill(path)
    text = path.read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD" not in added and "POSTGRES_PASSWORD=x1" in text and "SAMPLE_KEY=mine" in text
    assert "LANGFUSE_SECRET_KEY" in added and "APP_DB_PASSWORD" in added and "TEMPORAL_ADDRESS=localhost:7233" in text
    assert "GRAPH_NAME=caretaker_graph" in text and "EMBED_MODEL=poc-embed" in text
    # The address has no password: it is kept once, in APP_DB_PASSWORD, and added when the app connects.
    assert "DATABASE_URL=postgresql://caretaker@localhost:5433/caretaker" in text
    assert added == [line.split("=", 1)[0] for line in text.splitlines()[2:]]  # the names, in the order written
    assert local_env.fill(path) == []


def test_the_password_kept_apart_is_added_only_to_an_address_without_one(monkeypatch):
    from app import db
    monkeypatch.setenv("APP_DB_PASSWORD", "pw-1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://caretaker@localhost:5433/caretaker")
    assert db.password() == {"password": "pw-1"}
    monkeypatch.setenv("DATABASE_URL", "postgresql://caretaker:in-the-address@db.example:5432/caretaker")
    assert db.password() == {}
    monkeypatch.delenv("APP_DB_PASSWORD")
    monkeypatch.setenv("DATABASE_URL", "postgresql://caretaker@localhost:5433/caretaker")
    assert db.password() == {}


def test_the_tests_take_the_password_from_env_only_with_the_address_from_env(tmp_path, monkeypatch):
    from evals import database
    lines = ["DATABASE_URL=postgresql://caretaker@localhost:5433/caretaker", "APP_DB_PASSWORD=" + "pw-1"]
    (tmp_path / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(database, "ROOT", tmp_path)
    for name in ("TEST_DATABASE_URL", "DATABASE_URL", "APP_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert database.settings() == {"DATABASE_URL": "postgresql://caretaker@localhost:5433/caretaker",
                                   "APP_DB_PASSWORD": "pw-1"}
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://postgres@localhost:5432/postgres")
    assert database.settings() == {"DATABASE_URL": "postgresql://postgres@localhost:5432/postgres"}
