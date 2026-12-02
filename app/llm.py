"""The one way the app talks to a model: through the LiteLLM gateway, which traces every call in Langfuse.

    LITELLM_URL   the gateway (local: http://localhost:4000, from docker compose)
    LITELLM_KEY   the gateway key
    MODEL         the model name the gateway knows (local: poc-model)

The app never holds a provider key and never calls a provider directly: changing the model, or moving to the shared
gateway, is a change to .env only. `purpose` names the part and step ("receipts.category", "summarizer.answer"); it
becomes the trace name and tags in Langfuse, so every call can be found by who made it.
"""
from __future__ import annotations

import os

import httpx


class ModelOff(Exception):
    """No gateway set up, or it did not answer. Callers fall back to a person or say they can't answer."""


def on() -> bool:
    return bool(os.environ.get("LITELLM_URL", "").strip() and os.environ.get("MODEL", "").strip())


def chat(messages: list[dict], *, purpose: str, tools: list[dict] | None = None, max_tokens: int | None = None,
         timeout: float = 30, session: str | None = None, model: str | None = None,
         transport: httpx.BaseTransport | None = None) -> dict:
    """The model's message ({"content", "tool_calls"}). `model` overrides MODEL; "poc-check" is the gateway's fixed
    answer, for checking the gateway and its traces without a provider."""
    if not on():
        raise ModelOff()
    part = purpose.split(".", 1)[0]
    body = {"model": model or os.environ["MODEL"].strip(), "messages": messages, "temperature": 0,
            "metadata": {"trace_name": purpose, "generation_name": purpose, "tags": ["caretaker-poc", part],
                         "trace_metadata": {"part": part}, **({"session_id": session} if session else {})}}
    if tools:
        body["tools"] = tools
    if max_tokens:
        body["max_tokens"] = max_tokens
    url = os.environ["LITELLM_URL"].strip().rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {os.environ.get('LITELLM_KEY', '').strip()}"}
    try:
        with httpx.Client(transport=transport, timeout=timeout) as client:
            reply = client.post(url, json=body, headers=headers)
        reply.raise_for_status()
        return reply.json()["choices"][0]["message"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        raise ModelOff() from None
