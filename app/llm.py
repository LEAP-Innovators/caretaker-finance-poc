"""The one way the app talks to a model: through the LiteLLM gateway, which traces every call in Langfuse.

    LITELLM_URL   the gateway (local: http://localhost:4000, from docker compose)
    LITELLM_KEY   the gateway key
    MODEL         the model name the gateway knows (local: poc-model)
    EMBED_MODEL   the gateway's model for turning text into vectors (local: poc-embed), for GraphRAG

The app never holds a provider key and never calls a provider directly: changing the model, or moving to the shared
gateway, is a change to .env only. `purpose` names the part and step ("receipts.category", "summarizer.answer"); it
becomes the trace name and tags in Langfuse, so every call can be found by who made it.
"""
from __future__ import annotations

import os

import httpx


class ModelOff(Exception):
    """No gateway set up, or it did not answer. Callers fall back to a person or say they can't answer."""


class Blocked(ModelOff):
    """The provider's content filter turned the request down (for example a jailbreak attempt). A ModelOff, so callers
    that only know ModelOff still fall back; the question helper answers it with its off-topic line."""


def on() -> bool:
    return bool(os.environ.get("LITELLM_URL", "").strip() and os.environ.get("MODEL", "").strip())


def _metadata(purpose: str, session: str | None) -> dict:
    part = purpose.split(".", 1)[0]
    return {"trace_name": purpose, "generation_name": purpose, "tags": ["caretaker-poc", part],
            "trace_metadata": {"part": part}, **({"session_id": session} if session else {})}


def _post(path: str, body: dict, timeout: float, transport: httpx.BaseTransport | None) -> dict:
    url = os.environ["LITELLM_URL"].strip().rstrip("/") + path
    headers = {"Authorization": f"Bearer {os.environ.get('LITELLM_KEY', '').strip()}"}
    with httpx.Client(transport=transport, timeout=timeout) as client:
        reply = client.post(url, json=body, headers=headers)
    reply.raise_for_status()
    return reply.json()


def chat(messages: list[dict], *, purpose: str, tools: list[dict] | None = None, max_tokens: int | None = None,
         timeout: float = 30, session: str | None = None, model: str | None = None,
         transport: httpx.BaseTransport | None = None) -> dict:
    """The model's message ({"content", "tool_calls"}). `model` overrides MODEL; "poc-check" is the gateway's fixed
    answer, for checking the gateway and its traces without a provider."""
    if not on():
        raise ModelOff()
    body = {"model": model or os.environ["MODEL"].strip(), "messages": messages, "temperature": 0,
            "metadata": _metadata(purpose, session)}
    if tools:
        body["tools"] = tools
    if max_tokens:
        body["max_tokens"] = max_tokens
    try:
        return _post("/chat/completions", body, timeout, transport)["choices"][0]["message"]
    except httpx.HTTPStatusError as failed:
        if failed.response.status_code == 400 and "content_filter" in failed.response.text:
            raise Blocked() from None
        raise ModelOff() from None
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        raise ModelOff() from None


MAX_EMBED_TEXTS = 256


def embed(texts: list[str], *, purpose: str, timeout: float = 60, session: str | None = None,
          transport: httpx.BaseTransport | None = None) -> list[list[float]]:
    """One vector per text, in the same order, through the gateway's EMBED_MODEL (traced like chat)."""
    if not on() or not os.environ.get("EMBED_MODEL", "").strip():
        raise ModelOff()
    if not texts or len(texts) > MAX_EMBED_TEXTS or not all(isinstance(t, str) and t.strip() for t in texts):
        raise ValueError(f"1 to {MAX_EMBED_TEXTS} texts, none empty")
    body = {"model": os.environ["EMBED_MODEL"].strip(), "input": texts, "metadata": _metadata(purpose, session)}
    try:
        data = sorted(_post("/embeddings", body, timeout, transport)["data"], key=lambda d: d["index"])
        vectors = [list(map(float, d["embedding"])) for d in data]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        raise ModelOff() from None
    if len(vectors) != len(texts):
        raise ModelOff()
    return vectors
