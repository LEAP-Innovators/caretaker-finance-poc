"""Checks this machine's Temporal settings against the server they point at, in plain lines. Run it after changing
the Temporal lines in .env (a new server, namespace, key or certificate), before starting the app:

    .venv\\Scripts\\python -m scripts.temporal_check

It never prints a key or a certificate. What it checks:
    1. the settings make sense (TLS, key, certificates, the prefix that keeps this machine apart)
    2. the server answers and the namespace is there
    3. a tiny workflow goes there and back (start, a worker picks it up, the answer comes back), and how long it took
    4. whether the app's worker is connected to each part's task queue (start the app first to see it)
    5. whether the receipts Nexus endpoint is there and points at this machine's receipts queue
Exits 1 when 1 to 3 fail; 4 and 5 only warn.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from datetime import timedelta

from temporalio import workflow
from temporalio.service import RPCError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from app import env, temporal


@workflow.defn(name="CaretakerConnectionCheck")
class Ping:
    @workflow.run
    async def run(self, text: str) -> str:
        return f"back: {text}"


def say(ok: bool | None, text: str) -> None:
    print(f"  {'ok  ' if ok else 'WARN' if ok is None else 'FAIL'}  {text}")


def why(error: BaseException) -> str:
    if isinstance(error, RPCError):
        return f"{error.status.name}: {error.message}"
    if isinstance(error, asyncio.TimeoutError):
        return "no answer in time (address, port, firewall or TLS setting?)"
    text = str(error)
    lowered = text.lower()
    if "dns error" in lowered or "no such host" in lowered:
        return "the server name could not be found (check TEMPORAL_ADDRESS)"
    if "refused" in lowered:
        return "nothing answers at that address and port (check TEMPORAL_ADDRESS)"
    if any(word in lowered for word in ("tls", "certificate", "handshake", "invalid peer")):
        return f"the secure connection failed (check the TLS settings): {text[:200]}"
    if "unauthenticated" in lowered or "permission" in lowered or "401" in lowered:
        return f"the server did not accept this machine (API key or certificate?): {text[:200]}"
    return f"{type(error).__name__}: {text[:200]}"


def settings() -> bool:
    print("Settings (.env)")
    if not temporal.on():
        say(False, "TEMPORAL_ADDRESS is not set")
        return False
    try:
        options = temporal.connect_options()
    except temporal.Settings as problem:
        say(False, str(problem))
        return False
    tls = options.get("tls", False)
    kind = "off" if not tls else "on" if tls is True else "on, with the certificate settings given"
    say(True, f"server {env_value('TEMPORAL_ADDRESS')}, namespace {temporal.namespace()}")
    say(True, f"TLS {kind}; API key {'set' if 'api_key' in options else 'not set'}")
    if temporal.shared():
        say(True, f"shared server: this machine's queues, runs and endpoint start with '{temporal.scope()}'")
        if not env_value("TEMPORAL_QUEUE_PREFIX"):
            say(None, "TEMPORAL_QUEUE_PREFIX is not set, so a made-up name is used; a readable one (pushkar-) is "
                      "easier to find on the Temporal screen")
    else:
        say(True, "this machine's own server (docker compose)")
    return True


def env_value(name: str) -> str:
    return os.environ.get(name, "").strip()


async def server() -> bool:
    print("Server")
    try:
        client = await temporal.connect()
    except Exception as error:  # noqa: BLE001 (any failure is reported, never raised)
        say(False, f"cannot connect: {why(error)}")
        return False
    say(True, "connected")
    from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
    try:
        described = await client.workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=temporal.namespace()))
        days = described.config.workflow_execution_retention_ttl.ToTimedelta().days
        say(True, f"namespace {described.namespace_info.name} is there (keeps finished runs {days} day{"s" if days != 1 else ""})")
    except Exception as error:  # noqa: BLE001
        say(False, f"namespace {temporal.namespace()}: {why(error)}")
        return False
    return await round_trip(client)


async def round_trip(client) -> bool:
    """A test workflow there and back, then the worker and endpoint checks (those only warn)."""
    print("Round trip")
    queue = temporal.queue("connection-check")
    started = time.perf_counter()
    try:
        async with Worker(client, task_queue=queue, workflows=[Ping], workflow_runner=UnsandboxedWorkflowRunner()):
            answer = await client.execute_workflow(
                Ping.run, "hello", id=f"{temporal.scope()}connection-check-{uuid.uuid4().hex[:8]}", task_queue=queue,
                execution_timeout=timedelta(seconds=30))
    except Exception as error:  # noqa: BLE001
        say(False, f"a test workflow did not come back: {why(error)}")
        return False
    seconds = time.perf_counter() - started
    say(answer == "back: hello", f"a test workflow went there and back in {seconds:.1f} s")
    if seconds > 3:
        say(None, "that is slow; every bill and chat answer takes a few of these trips")
    await pollers(client)
    await nexus(client)
    return answer == "back: hello"


async def pollers(client) -> None:
    print("The app's worker")
    from temporalio.api.enums.v1 import TaskQueueType
    from temporalio.api.taskqueue.v1 import TaskQueue
    from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest

    from app.worker import PARTS
    for part in PARTS:
        name = temporal.queue(part.TASK_QUEUE)
        try:
            described = await client.workflow_service.describe_task_queue(DescribeTaskQueueRequest(
                namespace=temporal.namespace(), task_queue=TaskQueue(name=name),
                task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW))
            count = len(described.pollers)
            say(True if count else None, f"{name}: {count} worker{'s' if count != 1 else ''} connected"
                + ("" if count else " (start the app, then run this again)"))
        except Exception as error:  # noqa: BLE001
            say(None, f"{name}: {why(error)}")


async def nexus(client) -> None:
    print("Nexus endpoint (agents read bills through it)")
    from temporalio.api.operatorservice.v1 import ListNexusEndpointsRequest

    from app.receipts.workflows import NEXUS_ENDPOINT, TASK_QUEUE
    name, queue = temporal.endpoint(NEXUS_ENDPOINT), temporal.queue(TASK_QUEUE)
    try:
        found = await client.operator_service.list_nexus_endpoints(ListNexusEndpointsRequest(name=name))
    except Exception as error:  # noqa: BLE001
        say(None, f"cannot look at endpoints ({why(error)}); ask the server's owner to make '{name}' "
                  f"pointing at namespace {temporal.namespace()}, task queue {queue}")
        return
    if not found.endpoints:
        who = "the app makes it when it starts" if temporal.make_endpoints() else "ask the server's owner to make it"
        say(None, f"'{name}' is not there yet; {who} (namespace {temporal.namespace()}, task queue {queue})")
        return
    target = found.endpoints[0].spec.target.worker
    right = target.namespace == temporal.namespace() and target.task_queue == queue
    say(right or None, f"'{name}' points at namespace {target.namespace}, task queue {target.task_queue}"
        + ("" if right else f"; it should be {temporal.namespace()} / {queue}"))


async def main() -> int:
    env.load()
    if not settings():
        return 1
    return 0 if await server() else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
