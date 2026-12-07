"""The steps of the ScanBill workflow (workflows.py), run by the worker, and the receipts Nexus operation."""
from __future__ import annotations

import nexusrpc.handler
from temporalio import activity, nexus

from .. import db
from ..temporal import refuse, scope
from . import reading, service
from .workflows import NEXUS_ENDPOINT, TASK_QUEUE, WORKFLOWS, ReceiptsService, ScanBill, ScanRequest


def _refused(error: Exception):
    if isinstance(error, service.Refused):
        return refuse(error.reason, error.status)
    down = error.reason in service.READER_DOWN
    return refuse(error.reason, 503 if down else 400, retry=error.reason == "receipt_reader_unavailable")


@activity.defn(name="receipts.read_photo")
def read_photo(upload_key: str) -> None:
    try:
        service.read_upload(upload_key)
    except (service.Refused, reading.ScanFailure) as error:
        raise _refused(error) from None


@activity.defn(name="receipts.make_draft")
def make_draft(request: ScanRequest) -> dict:
    try:
        return service.scan_upload(request.upload_key, request.person_id, request.draft_id)
    except (service.Refused, reading.ScanFailure) as error:
        raise _refused(error) from None


ACTIVITIES = [read_photo, make_draft]


@nexusrpc.handler.service_handler(service=ReceiptsService)
class ReceiptsNexus:
    """read_receipt: runs ScanBill for the caller and returns its draft. The id is fixed by the draft id, so a caller
    that asks twice gets the same run."""

    @nexus.workflow_run_operation
    async def read_receipt(self, ctx: nexus.WorkflowRunOperationContext,
                           request: ScanRequest) -> nexus.WorkflowHandle[dict]:
        return await ctx.start_workflow(ScanBill.run, request, id=f"{scope()}receipts-scan-{request.draft_id}",
                                        static_summary=f"Read a receipt photo for {db.person_name(request.person_id)} "
                                                       "(asked by an agent)")


NEXUS = [ReceiptsNexus()]
__all__ = ["TASK_QUEUE", "WORKFLOWS", "ACTIVITIES", "NEXUS", "NEXUS_ENDPOINT"]
