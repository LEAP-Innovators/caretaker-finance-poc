"""Traces in Langfuse of what the app does: off unless it is set up.

    LANGFUSE_PUBLIC_KEY   the Langfuse project's public key
    LANGFUSE_SECRET_KEY   the project's secret key (a secret: .env or the host's secret store only)
    LANGFUSE_HOST         the Langfuse address (local: http://localhost:3100)
    LANGFUSE_CONTENT      "off" keeps questions, answers and model messages out of Langfuse: names, timings, models,
                          token counts and errors are still sent. Default: on.
    LANGFUSE_ENVIRONMENT  optional label for where the app runs (local, qa, live)

What is traced:
    a question in the chat      one trace (session = the conversation, user = the caller); inside it a span per
                                look-up (what was asked and how much came back, never the figures) and a generation
                                per model call (messages, answer, model, tokens)
    a receipt scan step         one trace per step (session = the photo), with the model calls that pick the bill's
                                fields and suggest item categories
    a card statement step       one trace per step (session = the statement)
    any model call on its own   a generation in a trace of its own

Tracing never changes what a person sees: if Langfuse is down, slow or misbehaves, the app carries on and nothing is
recorded. The SDK sends in the background; nothing here waits on Langfuse.
"""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

log = logging.getLogger("caretaker.tracing")

_client: Any = None  # the Langfuse client, made the first time it is needed; False when it could not be made
_inside: ContextVar[bool] = ContextVar("caretaker_tracing_inside", default=False)


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def on() -> bool:
    """Whether traces are sent: all three Langfuse settings are present."""
    return bool(_env("LANGFUSE_PUBLIC_KEY") and _env("LANGFUSE_SECRET_KEY") and _env("LANGFUSE_HOST"))


def content() -> bool:
    """Whether questions, answers and model messages go into traces (LANGFUSE_CONTENT=off keeps them out)."""
    return _env("LANGFUSE_CONTENT").lower() not in ("off", "0", "false", "no")


def use(client: Any) -> None:
    """Uses this client from now on (tests pass one that keeps spans in memory); None goes back to .env."""
    global _client
    _client = client


def _langfuse() -> Any:
    """The client, or None when tracing is off or the client could not be made (then nothing is ever recorded)."""
    global _client
    if _client is not None:
        return _client or None
    if not on():
        return None
    try:
        from langfuse import Langfuse
        from opentelemetry.sdk.trace import TracerProvider

        # Its own provider, so nothing else in the process starts sending spans to Langfuse.
        _client = Langfuse(public_key=_env("LANGFUSE_PUBLIC_KEY"), secret_key=_env("LANGFUSE_SECRET_KEY"),
                           base_url=_env("LANGFUSE_HOST"), environment=_env("LANGFUSE_ENVIRONMENT") or None,
                           tracer_provider=TracerProvider())
    except Exception:  # a bad setting or a missing package: carry on untraced
        log.warning("Langfuse could not be set up; traces are off", exc_info=True)
        _client = False
    return _client or None


class Observation:
    """One span or generation. `update` adds what is known when the work ends; it never raises."""

    def __init__(self, inner: Any = None):
        self._inner = inner

    def update(self, *, output: Any = None, model: str | None = None, usage: dict | None = None,
               metadata: dict | None = None, level: str | None = None, status: str | None = None) -> None:
        if self._inner is None:
            return
        fields: dict[str, Any] = {}
        if output is not None and content():
            fields["output"] = output
        if model:
            fields["model"] = model
        if usage:
            fields["usage_details"] = usage
        if metadata:
            fields["metadata"] = metadata
        if level:
            fields["level"] = level
        if status:
            fields["status_message"] = status[:300]
        if not fields:
            return
        try:
            self._inner.update(**fields)
        except Exception:
            log.debug("Langfuse update failed", exc_info=True)


OFF = Observation()


def usage(reply: dict) -> dict | None:
    """The token counts of a chat or embedding reply, as Langfuse names them."""
    counts = reply.get("usage") if isinstance(reply, dict) else None
    if not isinstance(counts, dict):
        return None
    named = {"input": counts.get("prompt_tokens"), "output": counts.get("completion_tokens"),
             "total": counts.get("total_tokens")}
    # Input the provider served from its cache (the same opening text as an earlier call) is billed at a quarter of
    # the price: counted apart, so Langfuse's cost for the call is what it really cost.
    details = counts.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if isinstance(cached, int) and not isinstance(cached, bool) and isinstance(named["input"], int) and (
            0 < cached <= named["input"]):
        named["input"] -= cached
        named["input_cached_tokens"] = cached
    return {key: value for key, value in named.items() if isinstance(value, int)} or None


@contextmanager
def _opened(make) -> Iterator[Observation]:
    """Runs the body inside the Langfuse context that `make` opens. Langfuse failing to open or close is logged and
    ignored; the body's own error is noted on the observation and raised as it was."""
    try:
        manager = make()
        inner = manager.__enter__()
    except Exception:
        log.debug("Langfuse span could not start", exc_info=True)
        yield OFF
        return
    token = _inside.set(True)
    observation = Observation(inner)
    try:
        yield observation
    except BaseException as error:
        observation.update(level="ERROR", status=type(error).__name__)
        raise
    finally:
        _inside.reset(token)
        try:
            manager.__exit__(None, None, None)
        except Exception:
            log.debug("Langfuse span could not end", exc_info=True)


def _input(value: Any) -> Any:
    return value if value is not None and content() else None


@contextmanager
def trace(name: str, *, session: str | None = None, user: str | None = None, input: Any = None,
          metadata: dict | None = None) -> Iterator[Observation]:
    """One thing a person does (a question, a scan step). Inside another trace it is a span of that one."""
    client = _langfuse()
    if client is None:
        yield OFF
        return
    if _inside.get():
        with observe(name, input=input, metadata=metadata) as span:
            yield span
        return
    part = name.split(".", 1)[0]

    @contextmanager
    def root():
        from langfuse import propagate_attributes

        with client.start_as_current_observation(name=name, as_type="span", input=_input(input),
                                                 metadata=metadata) as span:
            with propagate_attributes(trace_name=name, session_id=session, user_id=user,
                                      tags=["caretaker-poc", part]):
                yield span

    with _opened(root) as observation:
        yield observation


@contextmanager
def observe(name: str, *, kind: str = "span", input: Any = None, model: str | None = None,
            metadata: dict | None = None) -> Iterator[Observation]:
    """A step inside the current trace (or a trace of its own): kind is span, tool, generation or embedding."""
    client = _langfuse()
    if client is None:
        yield OFF
        return
    fields: dict[str, Any] = {"name": name, "as_type": kind, "input": _input(input), "metadata": metadata}
    if model and kind in ("generation", "embedding"):
        fields["model"] = model
    with _opened(lambda: client.start_as_current_observation(**fields)) as observation:
        yield observation


def gateway_ids() -> dict:
    """For a call through the LiteLLM gateway made inside a trace: the trace and step it belongs to, so a gateway that
    also logs to Langfuse puts its entry in the same trace instead of a trace of its own."""
    client = _langfuse()
    if client is None or not _inside.get():
        return {}
    try:
        trace_id, step_id = client.get_current_trace_id(), client.get_current_observation_id()
    except Exception:
        return {}
    return {"existing_trace_id": trace_id, "parent_observation_id": step_id} if trace_id and step_id else {}


def flush() -> None:
    """Sends what is waiting (the SDK also does this in the background and when the process ends)."""
    client = _langfuse()
    if client is not None:
        try:
            client.flush()
        except Exception:
            log.debug("Langfuse flush failed", exc_info=True)
