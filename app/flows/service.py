"""The API side of the cross-part flows (workflows.py): after a bill is saved, the graph at start, a scan through Nexus.

Without Temporal (tests and offline evals) the same steps run in the API process.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from starlette.concurrency import run_in_threadpool

from .. import db, graph, temporal
from ..receipts import service as receipts
from ..receipts.workflows import NEXUS_ENDPOINT
from ..reconcile import rematch
from .workflows import TASK_QUEUE, BillSaved, BillSavedRequest, NexusScan, ScanViaNexus, SyncGraph, SyncRequest

log = logging.getLogger("caretaker.flows")
AFTER_SAVE_WAIT = timedelta(seconds=30)


def _sync_now(person_id: str | None) -> str:
    if not graph.on():
        return "off"
    try:
        graph.sync(person_id)
        return "synced"
    except graph.GraphOff:
        return "behind"


async def bill_saved(bill_id: str, person_id: str) -> dict:
    """{"matched": [...], "flags": [...], "graph": "synced" | "behind" | "off"}. Never fails: the bill is saved
    already, with its follow-up work in pending_work; that is marked done here, or left for catch_up when it failed."""
    try:
        result = await _run_bill_saved(bill_id, person_id)
    except Exception as error:  # the bill stays saved whatever happens here
        log.warning("After-save flow for %s did not finish (%s)", bill_id, type(error).__name__)
        await run_in_threadpool(_tried, bill_id, type(error).__name__)
        return {"matched": [], "flags": [], "graph": "behind"}
    # The graph not brought up to date is work left too: it stays for catch_up ("off", no graph at all, is done).
    await run_in_threadpool(_tried, bill_id, "graph_behind" if result.get("graph") == "behind" else None)
    return result


async def _run_bill_saved(bill_id: str, person_id: str) -> dict:
    if temporal.on():
        return await temporal.run(BillSaved.run, BillSavedRequest(bill_id, person_id),
                                  workflow_id=f"bill-saved-{bill_id}", task_queue=temporal.queue(TASK_QUEUE),
                                  wait=AFTER_SAVE_WAIT,
                                  summary=f"After a receipt is recorded for {await run_in_threadpool(db.person_name, person_id)}: "
                                          "reconcile it with a transaction, update the graph")
    result = await run_in_threadpool(rematch.bill_saved, bill_id)
    return {**result, "graph": await run_in_threadpool(_sync_now, person_id)}


def _tried(bill_id: str, error: str | None) -> None:
    """One more try of a bill's follow-up work: done when there was no error, else the error type is kept."""
    with db.session() as conn:
        conn.execute("""update pending_work set tries = tries + 1, last_error = ?,
                        done_at = case when cast(? as text) is null then cast(? as text) end
                        where bill_id = ? and kind = 'bill_saved' and done_at is null""",
                     (error, error, db.now(), bill_id))


def _undone(limit: int) -> list[dict]:
    with db.session() as conn:
        return conn.execute("""select bill_id, person_id from pending_work where kind = 'bill_saved' and done_at is null
                               order by created_at limit ?""", (limit,)).fetchall()


async def catch_up(limit: int = 20) -> int:
    """Runs follow-up work left undone (Temporal was down, the app stopped mid-way), oldest first. Matching a bill
    again changes nothing, so a try that did more than it recorded is safe to repeat. Returns how many are done now."""
    done = 0
    for row in await run_in_threadpool(_undone, limit):
        await bill_saved(row["bill_id"], row["person_id"])
        done += not any(r["bill_id"] == row["bill_id"] for r in await run_in_threadpool(_undone, limit))
    return done


_background: set[asyncio.Task] = set()


def catch_up_soon() -> None:
    """Starts catch_up in the background unless one runs already: at app start, and after a save whose own work
    went through (so the platform is up). The caller does not wait for it."""
    if any(not task.done() for task in _background):
        return
    task = asyncio.get_running_loop().create_task(catch_up())
    _background.add(task)
    task.add_done_callback(_background.discard)


def stop_catching_up() -> None:
    for task in list(_background):
        task.cancel()


async def sync_graph_at_start() -> bool:
    """Starts the whole-graph sync without waiting. False when there is no graph or no Temporal."""
    if not (temporal.on() and graph.on()):
        return False
    return await temporal.start(SyncGraph.run, SyncRequest(), workflow_id="graph-sync-all",
                                task_queue=temporal.queue(TASK_QUEUE),
                                summary="Load every resident's receipts and transactions into the graph")


async def scan_via_nexus(photo: bytes, person_id: str) -> dict:
    """A bill read through the receipts Nexus endpoint, returned as a draft for a person to check. Raises
    receipts.Refused or temporal.Refused. Offline, the bill is read in the app."""
    if not temporal.on():
        return await run_in_threadpool(receipts.scan, photo, person_id)
    key = await run_in_threadpool(receipts.keep_upload, photo)
    draft_id = db.new_id("d")
    call = NexusScan(temporal.endpoint(NEXUS_ENDPOINT), {"upload_key": key, "person_id": person_id,
                                                         "draft_id": draft_id})
    return await temporal.run(ScanViaNexus.run, call, workflow_id=f"nexus-scan-{draft_id}",
                              task_queue=temporal.queue(TASK_QUEUE),
                              summary=f"An agent asks the receipts service to read a receipt for "
                                      f"{await run_in_threadpool(db.person_name, person_id)}")
