"""The steps of the ScanBill workflow (workflows.py), run by the worker. Plain functions over the receipts service."""
from __future__ import annotations

from temporalio import activity

from ..temporal import refuse
from . import reading, service
from .workflows import TASK_QUEUE, WORKFLOWS, ScanRequest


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
__all__ = ["TASK_QUEUE", "WORKFLOWS", "ACTIVITIES"]
