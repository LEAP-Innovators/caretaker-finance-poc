"""Running ReadPolicy (workflows.py): on Temporal when it is set, else the same steps in this process."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from starlette.concurrency import run_in_threadpool

from .. import temporal
from . import service
from .workflows import TASK_QUEUE, ReadPolicy

log = logging.getLogger("caretaker.safe")
READ_WAIT = timedelta(seconds=120)
_running: set[asyncio.Task] = set()


def _summary(title: str) -> str:
    return f"Read a policy into SAFE: {title[:80]}"


async def read_now(document_id: str, title: str) -> dict:
    """Reads the document and returns its summary. A reading that takes longer than READ_WAIT goes on by itself:
    the summary then still says 'reading'."""
    if temporal.on():
        try:
            return await temporal.run(ReadPolicy.run, document_id, workflow_id=f"read-policy-{document_id}",
                                      task_queue=temporal.queue(TASK_QUEUE), wait=READ_WAIT, summary=_summary(title))
        except temporal.Refused as refused:
            if refused.reason != "workflow_too_slow":
                log.warning("Reading policy %s did not finish (%s)", document_id, refused.reason)
            return await run_in_threadpool(_current, document_id)
    return await run_in_threadpool(service.ingest, document_id)


def _current(document_id: str) -> dict:
    from .. import db
    with db.session() as conn:
        return service._summary(conn, document_id)


async def read_later(document_ids: list[str]) -> None:
    """Starts reading each document without waiting (the seed's policies when the app starts)."""
    for document_id in document_ids:
        if temporal.on():
            if await temporal.start(ReadPolicy.run, document_id, workflow_id=f"read-policy-{document_id}",
                                    task_queue=temporal.queue(TASK_QUEUE), summary=_summary(document_id)):
                continue
        task = asyncio.create_task(_read_here(document_id))
        _running.add(task)
        task.add_done_callback(_running.discard)


async def _read_here(document_id: str) -> None:
    try:
        await run_in_threadpool(service.ingest, document_id)
    except Exception as error:  # noqa: BLE001 (a failed reading is logged; the document says 'reading' until retried)
        log.warning("Reading policy %s did not finish (%s)", document_id, type(error).__name__)


async def wait_for_reading() -> None:
    """For tests and evals: until the readings this process started are done."""
    while _running:
        await asyncio.gather(*list(_running), return_exceptions=True)
