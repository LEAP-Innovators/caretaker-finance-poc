"""Temporal for every part: the API starts a workflow and waits for its answer; a worker runs the steps.

    TEMPORAL_ADDRESS     the server (local: localhost:7233, from docker compose). Not set: steps run in the API
                         process instead; only the tests and the offline evals use that.
    TEMPORAL_NAMESPACE   caretaker-poc

A shared server elsewhere (the same code, only .env changes; check it with `python -m scripts.temporal_check`):
    TEMPORAL_API_KEY       an API key, if the server asks for one (turns TLS on)
    TEMPORAL_TLS           on / off; unset: on when there is a key or a certificate, or the port is 443
    TEMPORAL_TLS_CA        the server's CA certificate (PEM file), if it is not a public one
    TEMPORAL_TLS_CERT      this machine's client certificate and its key (PEM files), if the server asks for
    TEMPORAL_TLS_KEY       mutual TLS; both or neither
    TEMPORAL_TLS_SERVER_NAME  the name on the server's certificate, if it differs from the address
    TEMPORAL_QUEUE_PREFIX  what keeps this machine's work apart (see scope()); set a short readable one, e.g. pushkar-
    TEMPORAL_MAKE_ENDPOINTS  0 when the server's owner makes the Nexus endpoints (the app may not be allowed to)

How a part adds its work (receipts/workflows.py is the example):
    1. workflows.py: the workflow class only, calling its steps by name; it imports nothing from the app.
       steps.py: the steps (activities), plain functions. A step raises refuse(reason, status) for a person's
       mistake; that is never retried.
    2. Add the steps module to app/worker.py PARTS.
    3. The route calls `await temporal.run(Workflow.run, request, workflow_id=..., task_queue=...)`; a refusal comes
       back as Refused(reason, status), the same as when the step runs in the API.
Workflow ids are fixed by the request (for example receipts-scan-<draft id>), so a retried request never runs twice.

Nexus: a part can offer an operation to other parts and teams (receipts offers read_receipt). The worker registers the
part's handlers and makes its endpoint (`ensure_endpoint`); callers name the endpoint, never the part's queue.
"""
from __future__ import annotations

import asyncio
import getpass
import hashlib
import logging
import os
import re
import socket
from datetime import timedelta
from pathlib import Path
from typing import Any

from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError, FailureError, WorkflowAlreadyStartedError
from temporalio.service import TLSConfig

WAIT = timedelta(seconds=90)
_client: Client | None = None
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
PREFIX = re.compile(r"[a-z][a-z0-9-]{0,30}-")  # a queue, workflow id and Nexus endpoint name can all start with it
YES, NO = {"1", "true", "on", "yes"}, {"0", "false", "off", "no"}
log = logging.getLogger("caretaker.temporal")


class Refused(Exception):
    def __init__(self, reason: str, status: int = 400):
        self.reason, self.status = reason, status
        super().__init__(reason)


class Settings(Exception):
    """A Temporal setting in .env that cannot work, in plain words (never a key's value)."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def on() -> bool:
    return bool(_env("TEMPORAL_ADDRESS"))


def host() -> str:
    """The server's host name, without the port (host:port, or [ipv6]:port)."""
    address = _env("TEMPORAL_ADDRESS").lower()
    if address.startswith("["):
        return address[1:].split("]", 1)[0]
    return address.rsplit(":", 1)[0] if address.count(":") == 1 else address


def shared() -> bool:
    """The server is not this machine's own (docker compose): other machines may use the same namespace."""
    return on() and host() not in LOCAL_HOSTS


def scope() -> str:
    """What keeps this machine's work apart on a shared server. Each laptop has its own database, so its workflows must
    run on its own worker: its task queues, workflow ids and Nexus endpoints all start with this. TEMPORAL_QUEUE_PREFIX
    sets it (tests use it too); unset on a shared server it is a stable name made from this machine, with nothing
    personal in it (dev-<6 letters>-). On this machine's own server it is empty."""
    chosen = _env("TEMPORAL_QUEUE_PREFIX").lower()
    if chosen:
        return chosen if chosen.endswith("-") else chosen + "-"
    if not shared():
        return ""
    return "dev-" + hashlib.sha256(f"{socket.gethostname()}/{getpass.getuser()}".encode()).hexdigest()[:6] + "-"


def queue(name: str) -> str:
    """A part's task queue, kept apart by scope()."""
    return scope() + name


def namespace() -> str:
    return _env("TEMPORAL_NAMESPACE") or "caretaker-poc"


def make_endpoints() -> bool:
    return _env("TEMPORAL_MAKE_ENDPOINTS").lower() not in NO


def _pem(name: str) -> bytes | None:
    path = _env(name)
    if not path:
        return None
    try:
        return Path(path).expanduser().read_bytes()
    except OSError:
        raise Settings(f"{name} points to a file that cannot be read: {path}") from None


def connect_options() -> dict[str, Any]:
    """Client.connect's options from .env: namespace, TLS and API key. Raises Settings for a setting that cannot work."""
    prefix = _env("TEMPORAL_QUEUE_PREFIX")
    if prefix and not PREFIX.fullmatch(scope()):
        raise Settings("TEMPORAL_QUEUE_PREFIX must be a short name of lowercase letters, digits and hyphens that "
                       "starts with a letter, for example pushkar-")
    key, tls_flag = _env("TEMPORAL_API_KEY"), _env("TEMPORAL_TLS").lower()
    if tls_flag and tls_flag not in YES | NO:
        raise Settings("TEMPORAL_TLS must be on or off (or left empty)")
    ca, cert, private = _pem("TEMPORAL_TLS_CA"), _pem("TEMPORAL_TLS_CERT"), _pem("TEMPORAL_TLS_KEY")
    if bool(cert) != bool(private):
        raise Settings("TEMPORAL_TLS_CERT and TEMPORAL_TLS_KEY go together: set both or neither")
    server_name = _env("TEMPORAL_TLS_SERVER_NAME")
    port_443 = _env("TEMPORAL_ADDRESS").endswith(":443")
    use_tls = tls_flag in YES or (tls_flag not in NO and bool(key or ca or cert or server_name or port_443))
    if key and not use_tls:
        raise Settings("TEMPORAL_API_KEY needs TLS: leave TEMPORAL_TLS empty or set it on")
    options: dict[str, Any] = {"namespace": namespace()}
    if use_tls:
        options["tls"] = (TLSConfig(server_root_ca_cert=ca, client_cert=cert, client_private_key=private,
                                    domain=server_name or None)
                          if ca or cert or server_name else True)
    if key:
        options["api_key"] = key
    return options


async def connect(timeout: float = 15) -> Client:
    """A new connection with the .env settings. Raises Settings, or the server's own error."""
    return await asyncio.wait_for(Client.connect(_env("TEMPORAL_ADDRESS"), **connect_options()), timeout)


async def client() -> Client:
    """One connection per app run (forget() drops it when the app stops)."""
    global _client
    if _client is None:
        try:
            _client = await connect()
        except Settings as problem:
            log.warning("Temporal settings: %s", problem)
            raise Refused("workflows_unavailable", 503) from None
        except Exception as error:
            log.warning("Temporal server %s not reachable (%s)", _env("TEMPORAL_ADDRESS"), type(error).__name__)
            raise Refused("workflows_unavailable", 503) from None
    return _client


def forget() -> None:
    global _client
    _client = None


def refuse(reason: str, status: int = 400, retry: bool = False) -> ApplicationError:
    """The error a step raises for a refusal. Not retried unless `retry` (a reader that is down may come back)."""
    return ApplicationError(reason, status, type=reason, non_retryable=not retry)


def refusal(error: BaseException) -> Refused:
    """The first refusal in a failed workflow's chain of causes."""
    seen = error
    while seen is not None:
        if isinstance(seen, ApplicationError) and seen.type:
            status = seen.details[0] if seen.details and isinstance(seen.details[0], int) else 400
            return Refused(seen.type, status)
        seen = getattr(seen, "cause", None) or seen.__cause__
    return Refused("workflow_failed", 500)


async def start(workflow: Any, request: Any, *, workflow_id: str, task_queue: str, summary: str | None = None) -> bool:
    """Starts the workflow and does not wait. True when it runs on the server (started now, or this id was running
    already, as after an app restart: Temporal carries that run on); False when the server is not there, so the
    caller does the work itself. `summary`: one plain line the Temporal screen shows for this run."""
    try:
        await (await client()).start_workflow(workflow, request, id=scope() + workflow_id, task_queue=task_queue,
                                              static_summary=summary)
        return True
    except WorkflowAlreadyStartedError:  # doing it here as well would do the same work twice
        return True
    except Exception:
        forget()
        return False


def endpoint(name: str) -> str:
    """A Nexus endpoint's name. Endpoints belong to the whole server, so scope() keeps each machine's apart."""
    return scope() + name


async def ensure_endpoint(name: str, task_queue: str) -> None:
    """Makes the Nexus endpoint `name`, pointing at `task_queue` in this namespace, unless it is there already."""
    from temporalio.api.nexus.v1 import EndpointSpec, EndpointTarget
    from temporalio.api.operatorservice.v1 import CreateNexusEndpointRequest
    from temporalio.service import RPCError, RPCStatusCode
    target = EndpointTarget(worker=EndpointTarget.Worker(namespace=namespace(), task_queue=task_queue))
    try:
        await (await client()).operator_service.create_nexus_endpoint(
            CreateNexusEndpointRequest(spec=EndpointSpec(name=name, target=target)))
    except RPCError as error:
        if error.status != RPCStatusCode.ALREADY_EXISTS:
            raise


async def run(workflow: Any, request: Any, *, workflow_id: str, task_queue: str, wait: timedelta = WAIT,
              summary: str | None = None) -> Any:
    """Starts the workflow (or joins it, if this id already runs) and returns its result. `summary`: one plain line
    the Temporal screen shows for this run (no amounts or card numbers: the screen is for staff who run the system)."""
    workflow_id = scope() + workflow_id  # another machine's run with the same id is never joined
    try:
        connected = await client()
        try:
            handle = await connected.start_workflow(workflow, request, id=workflow_id, task_queue=task_queue,
                                                    execution_timeout=wait, static_summary=summary)
        except WorkflowAlreadyStartedError:  # the same request again: wait for the run already going
            handle = connected.get_workflow_handle(workflow_id)
        return await asyncio.wait_for(handle.result(), wait.total_seconds() + 5)
    except WorkflowFailureError as failed:
        raise refusal(failed) from None
    except FailureError as failed:
        raise refusal(failed) from None
    except asyncio.TimeoutError:
        raise Refused("workflow_too_slow", 504) from None
    except Refused:
        raise
    except Exception:
        forget()
        raise Refused("workflows_unavailable", 503) from None
