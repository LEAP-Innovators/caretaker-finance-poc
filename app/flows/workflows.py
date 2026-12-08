"""Flows that cross parts, on Temporal (the pattern is in app/temporal.py).

    BillSaved(bill_id, person_id)        after Receipts saves a bill
      1. reconcile.rematch_bill          card lines still waiting for a bill are matched again (reconcile/rematch.py)
      2. graph.sync                      the person's part of the graph is written again (app/graph.py). A graph that
                                         is off or down never fails the flow: the next sync catches up.
    SyncGraph(person_id or None)         the whole graph (when the app starts), or one person's part; a graph that
                                         is off or down ends it as "behind", never as a failed run
    ScanViaNexus(endpoint, request)      reads a bill through the receipts Nexus endpoint, the way any other part or
                                         team asks for it: the caller knows the endpoint name, not the receipts queue

This file holds only the workflows: it imports nothing from the app, so Temporal can replay it safely.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

TASK_QUEUE = "flows"


@dataclass
class BillSavedRequest:
    bill_id: str
    person_id: str


@dataclass
class SyncRequest:
    person_id: str | None = None


@dataclass
class NexusScan:
    endpoint: str
    request: dict = field(default_factory=dict)   # {"upload_key", "person_id", "draft_id"}


def _graph_outcome(error: ActivityError) -> str:
    cause = error.cause
    return "off" if isinstance(cause, ApplicationError) and cause.type == "graph_off" else "behind"


@workflow.defn(name="BillSaved")
class BillSaved:
    @workflow.run
    async def run(self, request: BillSavedRequest) -> dict:
        result = await workflow.execute_activity(
            "reconcile.rematch_bill", request.bill_id, result_type=dict,
            summary="Reconcile the new receipt with a transaction", start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=3))
        try:
            await workflow.execute_activity(
                "graph.sync", SyncRequest(request.person_id), result_type=dict,
                summary="Update this resident in the graph", start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=2))
            graph = "synced"
        except ActivityError as error:
            graph = _graph_outcome(error)
        return {**result, "graph": graph}


@workflow.defn(name="SyncGraph")
class SyncGraph:
    @workflow.run
    async def run(self, request: SyncRequest) -> dict:
        # A graph that is off or cannot be written (a database without Apache AGE) never fails the run, as in
        # BillSaved: the app answers without it, and the next sync catches up.
        try:
            written = await workflow.execute_activity(
                "graph.sync", request, result_type=dict, summary="Load all receipts and transactions into the graph",
                start_to_close_timeout=timedelta(seconds=120),
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=5), maximum_attempts=5))
        except ActivityError as error:
            return {"graph": _graph_outcome(error)}
        return {**written, "graph": "synced"}


@workflow.defn(name="ScanViaNexus")
class ScanViaNexus:
    @workflow.run
    async def run(self, call: NexusScan) -> dict:
        receipts = workflow.create_nexus_client(service="receipts", endpoint=call.endpoint)
        return await receipts.execute_operation("read_receipt", call.request, output_type=dict,
                                                schedule_to_close_timeout=timedelta(seconds=90))


WORKFLOWS = [BillSaved, SyncGraph, ScanViaNexus]
