"""The API side of the cross-part flows (workflows.py): after a bill is saved, the graph at start, a scan through Nexus.

Without Temporal (tests and offline evals) the same steps run in the API process.
"""
from __future__ import annotations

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
    already, and anything left undone here is caught up by the next run."""
    try:
        if temporal.on():
            return await temporal.run(BillSaved.run, BillSavedRequest(bill_id, person_id),
                                      workflow_id=f"bill-saved-{bill_id}", task_queue=temporal.queue(TASK_QUEUE),
                                      wait=AFTER_SAVE_WAIT,
                                      summary=f"After a bill is saved for {await run_in_threadpool(db.person_name, person_id)}: "
                                              "match it to the card statement, update the graph")
        result = await run_in_threadpool(rematch.bill_saved, bill_id)
        return {**result, "graph": await run_in_threadpool(_sync_now, person_id)}
    except Exception as error:  # the bill stays saved whatever happens here
        log.warning("After-save flow for %s did not finish (%s)", bill_id, type(error).__name__)
        return {"matched": [], "flags": [], "graph": "behind"}


async def sync_graph_at_start() -> bool:
    """Starts the whole-graph sync without waiting. False when there is no graph or no Temporal."""
    if not (temporal.on() and graph.on()):
        return False
    return await temporal.start(SyncGraph.run, SyncRequest(), workflow_id="graph-sync-all",
                                task_queue=temporal.queue(TASK_QUEUE),
                                summary="Copy every resident's bills and card payments into the graph")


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
                              summary=f"An agent asks the receipts service to read a bill for "
                                      f"{await run_in_threadpool(db.person_name, person_id)}")
