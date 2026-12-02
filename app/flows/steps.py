"""The steps of the cross-part flows (workflows.py), run by the worker."""
from __future__ import annotations

from temporalio import activity

from .. import graph
from ..reconcile import rematch
from ..temporal import refuse
from .workflows import TASK_QUEUE, WORKFLOWS, SyncRequest


@activity.defn(name="reconcile.rematch_bill")
def rematch_bill(bill_id: str) -> dict:
    return rematch.bill_saved(bill_id)


@activity.defn(name="graph.sync")
def sync_graph(request: SyncRequest) -> dict:
    try:
        return graph.sync(request.person_id)
    except graph.GraphOff as off:
        raise refuse(off.reason, 503, retry=off.reason == "graph_unavailable") from None


ACTIVITIES = [rematch_bill, sync_graph]
__all__ = ["TASK_QUEUE", "WORKFLOWS", "ACTIVITIES"]
