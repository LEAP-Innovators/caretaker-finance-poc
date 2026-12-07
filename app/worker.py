"""The Temporal worker: runs the steps of every part's workflows.

It starts with the app (set WORKER_IN_APP=0 to turn that off) or on its own:
    .venv/Scripts/python -m app.worker

A part joins by adding its steps module to PARTS. Each steps module has TASK_QUEUE, WORKFLOWS and ACTIVITIES
(receipts/steps.py and receipts/workflows.py are the example). A part that offers Nexus operations also has NEXUS (its
handlers) and NEXUS_ENDPOINT; the worker makes the endpoint. A server that cannot be reached is tried again every 5
seconds.
"""
from __future__ import annotations

import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from temporalio.worker import Worker

from . import db, env, temporal
from .flows import steps as flows_steps
from .receipts import steps as receipts_steps
from .reconcile import steps as reconcile_steps
from .safe import steps as safe_steps
from .summarizer import steps as summarizer_steps

PARTS = [receipts_steps, reconcile_steps, summarizer_steps, flows_steps, safe_steps]
RETRY_SECONDS = 5
log = logging.getLogger("caretaker.worker")


def in_app() -> bool:
    return temporal.on() and os.environ.get("WORKER_IN_APP", "1").strip() != "0"


async def endpoints() -> None:
    """The Nexus endpoint of every part that offers one. One that cannot be made is logged; the worker still runs.
    TEMPORAL_MAKE_ENDPOINTS=0: the server's owner makes them (on a shared server the app may not be allowed to)."""
    if not temporal.make_endpoints():
        return
    for part in PARTS:
        if getattr(part, "NEXUS", None):
            name = temporal.endpoint(part.NEXUS_ENDPOINT)
            try:
                await temporal.ensure_endpoint(name, temporal.queue(part.TASK_QUEUE))
            except Exception as error:
                log.warning("Nexus endpoint %s not made (%s)", name, type(error).__name__)


async def serve(stop: asyncio.Event | None = None) -> None:
    """Runs one worker per part until `stop` is set (or forever)."""
    stop = stop or asyncio.Event()
    with ThreadPoolExecutor(max_workers=8) as steps:
        while not stop.is_set():
            try:
                client = await temporal.client()
                await endpoints()
                workers = [Worker(client, task_queue=temporal.queue(part.TASK_QUEUE), workflows=part.WORKFLOWS,
                                  activities=part.ACTIVITIES, activity_executor=steps, max_concurrent_activities=4,
                                  nexus_service_handlers=getattr(part, "NEXUS", []))
                           for part in PARTS]
                running = [asyncio.create_task(w.run()) for w in workers]
                log.info("Worker running for %s (namespace %s)", ", ".join(temporal.queue(p.TASK_QUEUE) for p in PARTS),
                         temporal.namespace())
                stopped = asyncio.create_task(stop.wait())
                await asyncio.wait([stopped, *running], return_when=asyncio.FIRST_COMPLETED)
                await asyncio.gather(*(w.shutdown() for w in workers), return_exceptions=True)
                stopped.cancel()
            except temporal.Refused:
                log.warning("Temporal server not reachable; trying again in %s seconds", RETRY_SECONDS)
            except Exception as error:  # a worker that fails is started again
                log.warning("Worker stopped (%s); starting again in %s seconds", type(error).__name__, RETRY_SECONDS)
                temporal.forget()
            if not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), RETRY_SECONDS)
                except asyncio.TimeoutError:
                    pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    env.load()
    if not temporal.on():
        raise SystemExit("Set TEMPORAL_ADDRESS in .env (run scripts.local_env), then start docker compose.")
    db.init()
    asyncio.run(serve())


if __name__ == "__main__":
    main()
