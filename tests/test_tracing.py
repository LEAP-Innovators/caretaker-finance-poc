"""Langfuse traces (app/tracing.py): off without settings; one trace per question with a span per look-up and a
generation per model call; the receipt figures never sent; and Langfuse failing never changes an answer.

The spans are kept in memory by a real Langfuse client: nothing leaves the machine."""
import json
import uuid

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import db, llm, tracing
from app.summarizer import service

AZURE = {"UPSTREAM_API_BASE": "https://example.invalid", "UPSTREAM_API_KEY": "test-key",
         "UPSTREAM_MODEL": "azure/test-chat"}


@pytest.fixture
def spans():
    """A Langfuse client that keeps every span in memory; returns a function giving the finished spans by name."""
    from langfuse import Langfuse

    kept = InMemorySpanExporter()
    # The SDK keeps one client per public key: a new key per test, so each test gets its own spans.
    client = Langfuse(public_key=f"pk-lf-{uuid.uuid4().hex}", secret_key="sk-lf-test", base_url="http://127.0.0.1:9",
                      span_exporter=kept, tracer_provider=TracerProvider())
    tracing.use(client)

    def finished() -> dict:
        client.flush()
        return {span.name: span for span in kept.get_finished_spans()}
    yield finished
    tracing.use(None)


@pytest.fixture
def azure(monkeypatch):
    """The straight-to-Azure route, with the model's replies scripted: a look-up, then an answer."""
    for name, value in AZURE.items():
        monkeypatch.setenv(name, value)
    sent = []
    replies = [
        {"model": "gpt-test", "usage": {"prompt_tokens": 900, "completion_tokens": 12, "total_tokens": 912},
         "choices": [{"message": {"content": None, "tool_calls": [
             {"id": "t1", "type": "function", "function": {
                 "name": "month_summary", "arguments": json.dumps({"person_id": "p_a", "month": "2026-11"})}}]}}]},
        {"model": "gpt-test", "usage": {"prompt_tokens": 1500, "completion_tokens": 20, "total_tokens": 1520},
         "choices": [{"message": {"content": "Here is November for this resident."}}]},
    ]

    def post(path, body, timeout, transport, **_):
        sent.append(body)
        return replies[min(len(sent), len(replies)) - 1]
    monkeypatch.setattr(llm, "_post", post)
    return sent


def attributes(span) -> dict:
    return dict(span.attributes)


def test_off_without_all_three_settings(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-x")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-x")
    assert not tracing.on()  # no LANGFUSE_HOST
    with tracing.trace("summarizer.ask", session="v_1", input="q") as step:
        assert step is tracing.OFF
        step.update(output="a", usage={"input": 1})  # a no-op, never an error
        assert tracing.gateway_ids() == {}


def test_cached_input_is_counted_apart_so_the_cost_is_right():
    reply = {"usage": {"prompt_tokens": 3273, "completion_tokens": 77, "total_tokens": 3350,
                       "prompt_tokens_details": {"cached_tokens": 3072}}}
    assert tracing.usage(reply) == {"input": 201, "input_cached_tokens": 3072, "output": 77, "total": 3350}
    assert tracing.usage({"usage": {"prompt_tokens": 323, "completion_tokens": 119, "total_tokens": 442,
                                    "prompt_tokens_details": {"cached_tokens": 0}}}) == {
        "input": 323, "output": 119, "total": 442}
    for odd in (None, "x", True, 9999):  # not a count, or more than the input: left out
        assert tracing.usage({"usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11,
                                        "prompt_tokens_details": {"cached_tokens": odd}}})["input"] == 10


def test_a_question_is_one_trace_with_its_look_ups_and_model_calls(client, azure, spans):
    result = service.ask("ch_trace", "How did November go?", "p_a", "c_1", "2026-12-03")
    assert result["answer"].startswith("Here is November")
    found = spans()
    root, model, look_up = found["summarizer.ask"], found["summarizer.answer"], found["month_summary"]
    assert root.parent is None and look_up.parent.span_id == root.context.span_id
    assert model.parent.span_id == root.context.span_id
    assert {s.context.trace_id for s in found.values()} == {root.context.trace_id}
    top = attributes(root)
    assert (top["session.id"], top["user.id"], top["langfuse.trace.name"]) == (
        result["conversation_id"], "c_1", "summarizer.ask")
    assert top["langfuse.observation.input"] == "How did November go?"
    assert "Here is November" in top["langfuse.observation.output"]
    generations = [s for s in found.values() if attributes(s).get("langfuse.observation.type") == "generation"]
    assert generations, "each model call is a generation"
    made = attributes(model)
    assert made["langfuse.observation.model.name"] == "gpt-test"
    assert json.loads(made["langfuse.observation.usage_details"]) in (
        {"input": 900, "output": 12, "total": 912}, {"input": 1500, "output": 20, "total": 1520})
    tool = attributes(look_up)
    assert tool["langfuse.observation.type"] == "tool"
    assert json.loads(tool["langfuse.observation.input"]) == {"person_id": "p_a", "month": "2026-11"}
    # What a look-up found goes in as how much, never the amounts it returned.
    counted = json.loads(tool["langfuse.observation.output"])
    assert counted and all(isinstance(n, int) for n in counted.values()), counted
    assert not any("total" in key or "cents" in key for key in counted)


def test_content_off_keeps_questions_and_messages_out(client, azure, spans, monkeypatch):
    monkeypatch.setenv("LANGFUSE_CONTENT", "off")
    service.ask("ch_quiet", "How did November go?", "p_a", "c_1", "2026-12-03")
    for span in spans().values():
        kept = attributes(span)
        assert "langfuse.observation.input" not in kept and "langfuse.observation.output" not in kept, span.name
    assert attributes(spans()["summarizer.answer"])["langfuse.observation.model.name"] == "gpt-test"


def test_through_the_gateway_the_call_joins_the_same_trace(client, monkeypatch, spans):
    monkeypatch.setenv("LITELLM_URL", "http://gateway.invalid")
    monkeypatch.setenv("MODEL", "poc-model")
    sent = []
    monkeypatch.setattr(llm, "_post", lambda path, body, *a, **k: sent.append(body) or {
        "choices": [{"message": {"content": "ok"}}]})
    with tracing.trace("summarizer.ask", session="v_9") as root:
        llm.chat([{"role": "user", "content": "hi"}], purpose="summarizer.answer")
    meta = sent[0]["metadata"]
    found = spans()
    assert meta["existing_trace_id"] == format(found["summarizer.ask"].context.trace_id, "032x")
    assert meta["parent_observation_id"] == format(found["summarizer.answer"].context.span_id, "016x")
    assert root is not tracing.OFF


class Broken:
    """A Langfuse client that fails at everything."""

    def start_as_current_observation(self, **_):
        raise RuntimeError("langfuse is down")

    def get_current_trace_id(self):
        raise RuntimeError("langfuse is down")

    def flush(self):
        raise RuntimeError("langfuse is down")


class BrokenUpdates:
    """Spans open, but every update and every close fails."""

    def start_as_current_observation(self, **_):
        class Manager:
            def __enter__(self):
                class Span:
                    def update(self, **_):
                        raise RuntimeError("no update")
                return Span()

            def __exit__(self, *_):
                raise RuntimeError("no close")
        return Manager()

    def get_current_trace_id(self):
        raise RuntimeError("no id")


@pytest.mark.parametrize("broken", [Broken(), BrokenUpdates()], ids=["down", "updates-fail"])
def test_langfuse_failing_never_changes_an_answer(client, azure, broken):
    tracing.use(None)
    plain = service.ask("ch_plain", "How did November go?", "p_a", "c_1", "2026-12-03")
    azure.clear()
    tracing.use(broken)
    traced = service.ask("ch_broken", "How did November go?", "p_a", "c_1", "2026-12-03")
    same = lambda reply: json.dumps({k: v for k, v in reply.items() if k != "conversation_id"}, sort_keys=True)
    assert same(traced).replace("ch_broken", "ch_plain") == same(plain)


def test_the_work_s_own_error_is_raised_and_marked(spans):
    with pytest.raises(ValueError):
        with tracing.trace("receipts.make_draft", session="s"):
            raise ValueError("bad photo")
    kept = attributes(spans()["receipts.make_draft"])
    assert kept["langfuse.observation.level"] == "ERROR"
    assert kept["langfuse.observation.status_message"] == "ValueError"


def test_a_card_statement_is_traced_step_by_step_without_amounts(client, spans):
    statement = db.ROOT / "seed/statements/p_a_2026-11.csv"
    imported = client.post("/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
                           files={"file": (statement.name, statement.read_bytes(), "text/csv")})
    assert imported.status_code == 200
    found = spans()
    names = {"reconcile.read_lines", "reconcile.match", "reconcile.check_unusual", "reconcile.finish"}
    assert names <= set(found)
    sessions = {attributes(found[name])["session.id"] for name in names}
    assert len(sessions) == 1
    finish = attributes(found["reconcile.finish"])
    assert json.loads(finish["langfuse.observation.metadata.lines"]) > 0
    for name in names:
        assert not any("amount" in key or "cents" in key for key in attributes(found[name])), name


def test_a_receipt_scan_is_two_traced_steps_under_one_session(client, spans):
    from app.receipts import service as receipts, steps
    from app.receipts.workflows import ScanRequest
    from tests.conftest import DEMO_PHOTO

    key = receipts.keep_upload(DEMO_PHOTO.read_bytes())
    steps.read_photo(key)
    draft = steps.make_draft(ScanRequest(key, "p_a", "d_trace01"))
    found = spans()
    read, made = attributes(found["receipts.read_photo"]), attributes(found["receipts.make_draft"])
    assert read["session.id"] == made["session.id"] == f"receipt-scan-{key[:16]}"
    assert json.loads(made["langfuse.observation.metadata.items"]) == len(draft["items"])
    assert not any("input" in k or "output" in k for k in {**read, **made})  # the receipt's words stay out
