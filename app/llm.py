"""The one way the app talks to a model. Two routes, chosen by .env:

Through the LiteLLM gateway (laptops: docker compose), which traces every call in Langfuse:
    LITELLM_URL   the gateway (local: http://localhost:4000)
    LITELLM_KEY   the gateway key
    MODEL         the model name the gateway knows (local: poc-model)
    EMBED_MODEL   the gateway's model for turning text into vectors (local: poc-embed), for GraphRAG

Straight to Azure OpenAI, when LITELLM_URL is not set (the hosted app: one container, no gateway beside it). The same
settings the gateway uses for the real model, so nothing new to keep secret:
    UPSTREAM_MODEL        azure/<chat deployment>
    UPSTREAM_EMBED_MODEL  azure/<embedding deployment> (optional: without it GraphRAG search is off)
    UPSTREAM_API_BASE     https://<resource>.openai.azure.com
    UPSTREAM_API_KEY      the Azure OpenAI key (a secret)
    UPSTREAM_API_VERSION  optional; AZURE_API_VERSION below when empty

Either way, when Langfuse is set up for the app (app/tracing.py), every call is a generation in the trace of what it
was for (a question, a scan step): messages, answer, model and tokens. Through the gateway the call also carries that
trace's ids, so a gateway that logs to Langfuse too adds its entry to the same trace.

`purpose` names the part and step ("receipts.category", "summarizer.answer"): the generation's name in Langfuse, and on
the gateway its trace name and tags, so every call can be found by who made it.
"""
from __future__ import annotations

import os

import httpx

from . import tracing

AZURE_API_VERSION = "2024-10-21"  # Azure OpenAI's stable version with tools


class ModelOff(Exception):
    """No gateway set up, or it did not answer. Callers fall back to a person or say they can't answer."""


class Blocked(ModelOff):
    """The provider's content filter turned the request down (for example a jailbreak attempt). A ModelOff, so callers
    that only know ModelOff still fall back; the question helper answers it with its off-topic line."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def gateway() -> bool:
    return bool(_env("LITELLM_URL") and _env("MODEL"))


def _deployment(setting: str) -> str:
    """The Azure deployment named in UPSTREAM_MODEL or UPSTREAM_EMBED_MODEL (azure/<deployment>), or ""."""
    value = _env(setting)
    return value.split("/", 1)[1].strip() if value.lower().startswith("azure/") and "/" in value else ""


def direct() -> bool:
    """Straight to Azure OpenAI: no gateway set, and the Azure settings are."""
    return not _env("LITELLM_URL") and bool(_env("UPSTREAM_API_BASE") and _env("UPSTREAM_API_KEY")
                                            and _deployment("UPSTREAM_MODEL"))


def on() -> bool:
    return gateway() or direct()


def route() -> str:
    """Which way model calls go, for /health and the logs: gateway, azure or off."""
    return "gateway" if gateway() else "azure" if direct() else "off"


def _metadata(purpose: str, session: str | None) -> dict:
    part = purpose.split(".", 1)[0]
    return {"trace_name": purpose, "generation_name": purpose, "tags": ["caretaker-poc", part],
            "trace_metadata": {"part": part}, **({"session_id": session} if session else {}),
            **tracing.gateway_ids()}


def _model_name(setting: str, gateway_model: str | None) -> str:
    """The model a call asks for, as Langfuse shows it: the gateway's name, or the Azure deployment."""
    return (gateway_model or "") if gateway() else _deployment(setting)


def _post(path: str, body: dict, timeout: float, transport: httpx.BaseTransport | None, *,
          deployment_setting: str = "UPSTREAM_MODEL") -> dict:
    """One call, by the route .env chooses. On Azure the deployment is in the address, the key goes in `api-key`, and
    the gateway-only fields (model name, Langfuse metadata) are left out."""
    if gateway():
        url = _env("LITELLM_URL").rstrip("/") + path
        headers = {"Authorization": f"Bearer {_env('LITELLM_KEY')}"}
    else:
        deployment = _deployment(deployment_setting)
        version = _env("UPSTREAM_API_VERSION") or AZURE_API_VERSION
        url = f"{_env('UPSTREAM_API_BASE').rstrip('/')}/openai/deployments/{deployment}{path}"
        headers = {"api-key": _env("UPSTREAM_API_KEY")}
        body = {key: value for key, value in body.items() if key not in ("model", "metadata")}
        with httpx.Client(transport=transport, timeout=timeout) as client:
            reply = client.post(url, params={"api-version": version}, json=body, headers=headers)
        reply.raise_for_status()
        return reply.json()
    with httpx.Client(transport=transport, timeout=timeout) as client:
        reply = client.post(url, json=body, headers=headers)
    reply.raise_for_status()
    return reply.json()


def chat(messages: list[dict], *, purpose: str, tools: list[dict] | None = None, max_tokens: int | None = None,
         timeout: float = 30, session: str | None = None, model: str | None = None,
         transport: httpx.BaseTransport | None = None) -> dict:
    """The model's message ({"content", "tool_calls"}). `model` overrides MODEL; "poc-check" is the gateway's fixed
    answer, for checking the gateway and its traces without a provider."""
    if not on() or (model == "poc-check" and not gateway()):  # the fixed answer lives on the gateway only
        raise ModelOff()
    asked = model or _env("MODEL")
    with tracing.observe(purpose, kind="generation", input=messages, model=_model_name("UPSTREAM_MODEL", asked),
                         metadata={"route": route(), "tools": [t.get("function", {}).get("name") for t in tools or []],
                                   "session": session}) as generation:
        body = {"model": asked, "messages": messages, "temperature": 0, "metadata": _metadata(purpose, session)}
        if tools:
            body["tools"] = tools
        if max_tokens:
            body["max_tokens"] = max_tokens
        try:
            reply = _post("/chat/completions", body, timeout, transport)
            message = reply["choices"][0]["message"]
        except httpx.HTTPStatusError as failed:
            if failed.response.status_code == 400 and "content_filter" in failed.response.text:
                raise Blocked() from None
            raise ModelOff() from None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            raise ModelOff() from None
        generation.update(output=message, model=reply.get("model") if isinstance(reply, dict) else None,
                          usage=tracing.usage(reply))
        return message


MAX_EMBED_TEXTS = 256


def embeds() -> bool:
    """Whether a model for turning text into vectors is set (search by meaning needs one)."""
    return bool(_env("EMBED_MODEL") if gateway() else direct() and _deployment("UPSTREAM_EMBED_MODEL"))


def embed(texts: list[str], *, purpose: str, timeout: float = 60, session: str | None = None,
          transport: httpx.BaseTransport | None = None) -> list[list[float]]:
    """One vector per text, in the same order: the gateway's EMBED_MODEL (traced like chat), or on Azure the
    UPSTREAM_EMBED_MODEL deployment."""
    if not embeds():
        raise ModelOff()
    if not texts or len(texts) > MAX_EMBED_TEXTS or not all(isinstance(t, str) and t.strip() for t in texts):
        raise ValueError(f"1 to {MAX_EMBED_TEXTS} texts, none empty")
    # The texts are item names and questions; only how many is traced, so a big index run stays small in Langfuse.
    with tracing.observe(purpose, kind="embedding", model=_model_name("UPSTREAM_EMBED_MODEL", _env("EMBED_MODEL")),
                         metadata={"route": route(), "texts": len(texts), "session": session}) as step:
        body = {"model": _env("EMBED_MODEL"), "input": texts, "metadata": _metadata(purpose, session)}
        try:
            reply = _post("/embeddings", body, timeout, transport, deployment_setting="UPSTREAM_EMBED_MODEL")
            data = sorted(reply["data"], key=lambda d: d["index"])
            vectors = [list(map(float, d["embedding"])) for d in data]
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            raise ModelOff() from None
        if len(vectors) != len(texts):
            raise ModelOff()
        step.update(usage=tracing.usage(reply), model=reply.get("model"))
        return vectors
