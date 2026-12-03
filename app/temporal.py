"""Temporal for every part: the API starts a workflow and waits for its answer; a worker runs the steps.

    TEMPORAL_ADDRESS     the server (local: localhost:7233, from docker compose). Not set: steps run in the API
                         process instead; only the tests and the offline evals use that.
    TEMPORAL_NAMESPACE   caretaker-poc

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
import os
from datetime import timedelta
from typing import Any

from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError, FailureError, WorkflowAlreadyStartedError

WAIT = timedelta(seconds=90)
_client: Client | None = None


class Refused(Exception):
    def __init__(self, reason: str, status: int = 400):
        self.reason, self.status = reason, status
        super().__init__(reason)


def on() -> bool:
    return bool(os.environ.get("TEMPORAL_ADDRESS", "").strip())


def queue(name: str) -> str:
    """A part's task queue. TEMPORAL_QUEUE_PREFIX keeps a test run apart from the app running on the same server."""
    return os.environ.get("TEMPORAL_QUEUE_PREFIX", "").strip() + name


def namespace() -> str:
    return os.environ.get("TEMPORAL_NAMESPACE", "").strip() or "caretaker-poc"


async def client() -> Client:
    """One connection per app run (forget() drops it when the app stops)."""
    global _client
    if _client is None:
        try:
            _client = await Client.connect(os.environ["TEMPORAL_ADDRESS"].strip(), namespace=namespace())
        except Exception:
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
    """Starts the workflow and does not wait. False when the server is not there or this id is running already.
    `summary`: one plain line the Temporal screen shows for this run."""
    try:
        await (await client()).start_workflow(workflow, request, id=workflow_id, task_queue=task_queue,
                                              static_summary=summary)
        return True
    except WorkflowAlreadyStartedError:
        return False
    except Exception:
        forget()
        return False


def endpoint(name: str) -> str:
    """A Nexus endpoint's name. Endpoints belong to the whole server, so the queue prefix keeps a test's apart."""
    return queue(name)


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
