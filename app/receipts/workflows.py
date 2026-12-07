"""Receipt scanning on Temporal: the pattern every part follows (see app/temporal.py).

    ScanBill(upload_key, person_id, draft_id)
      1. receipts.read_photo   the reader's answer for the photo (read on this machine, or the saved answer): its
                               printed lines, and the model's picks of the fields when a model is set. A reader that
                               fails is retried; a bad photo is not. The answer is saved by photo hash before the step
                               ends, so a retry never reads the photo or asks the model twice.
      2. receipts.make_draft   categories (rules, then the model through LiteLLM), possible copies, the draft row.
                               Safe to run twice: the draft id is fixed by the request.

This file holds only the workflow: it imports nothing from the app, so Temporal can replay it safely. The steps are in
steps.py. The workflow only passes ids between steps; the photo and the reader's answer stay on this machine's disk.

Receipt reading is also offered to other parts and teams as a Nexus operation: service "receipts", operation
read_receipt(ScanRequest) -> draft, on the endpoint NEXUS_ENDPOINT. It starts this same workflow (steps.py, ReceiptsNexus).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import nexusrpc
from temporalio import workflow
from temporalio.common import RetryPolicy

TASK_QUEUE = "receipts"
NEXUS_ENDPOINT = "caretaker-receipts"


@dataclass
class ScanRequest:
    upload_key: str
    person_id: str
    draft_id: str


@workflow.defn(name="ScanBill")
class ScanBill:
    @workflow.run
    async def run(self, request: ScanRequest) -> dict:
        await workflow.execute_activity(
            "receipts.read_photo", request.upload_key, summary="Read the photo's printed lines on this machine and pick the receipt's fields",
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=3))
        return await workflow.execute_activity(
            "receipts.make_draft", request, result_type=dict, summary="Turn the reading into a draft: items, expense categories, possible duplicates",
            start_to_close_timeout=timedelta(seconds=45),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=3))


@nexusrpc.service(name="receipts")
class ReceiptsService:
    read_receipt: nexusrpc.Operation[ScanRequest, dict]


WORKFLOWS = [ScanBill]
