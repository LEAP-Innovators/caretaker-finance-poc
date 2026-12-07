"""Receipt Scanning endpoints (spec section 4). Scanning runs as the ScanBill workflow on Temporal (workflows.py).

Saving a bill starts the BillSaved flow (app/flows): card lines waiting for a bill are matched again and the graph gets
the bill. The answer says what that changed: "matched_card_lines", new "flags", and "graph".
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from .. import access, db, temporal
from ..flows import service as flows
from . import categories, reading, service
from .workflows import TASK_QUEUE, ScanBill, ScanRequest

router = APIRouter(tags=["receipts"])
READ = access.require("receipts:read")
WRITE = access.require("receipts:write")


def refused(reason: str, status: int):
    raise HTTPException(status_code=status, detail=reason)


@router.get("/receipts/categories")
def category_list():
    """The fixed category names: not private, and the page needs them before it knows who is using it."""
    return list(categories.CATEGORIES)


@router.post("/receipts/scan")
async def scan(photo: UploadFile = File(...), person_id: str = Form(...), caller: access.Caller = Depends(WRITE)):
    data = await photo.read(reading.MAX_IMAGE_BYTES + 1)
    try:
        await run_in_threadpool(service.check_person, person_id)
        caller.check_person(person_id)
        if not temporal.on():  # tests and offline evals only
            return await run_in_threadpool(service.scan, data, person_id)
        key = await run_in_threadpool(service.keep_upload, data)
        draft_id = db.new_id("d")
        return await temporal.run(ScanBill.run, ScanRequest(key, person_id, draft_id),
                                  workflow_id=f"receipts-scan-{draft_id}", task_queue=temporal.queue(TASK_QUEUE),
                                  summary=f"Read a receipt photo for {await run_in_threadpool(db.person_name, person_id)}")
    except (service.Refused, temporal.Refused) as error:
        refused(error.reason, error.status)
    except reading.ScanFailure as failure:
        refused(failure.reason, 503 if failure.reason in service.READER_DOWN else 400)


@router.post("/receipts/{draft_id}/save")
async def save(draft_id: str, body: dict = Body(...), caller: access.Caller = Depends(WRITE)):
    try:
        caller.check_person(await run_in_threadpool(service.draft_person, draft_id))
        bill = await run_in_threadpool(service.save, draft_id, body)
    except service.Refused as error:
        refused(error.reason, error.status)
    after = await flows.bill_saved(bill["id"], bill["person_id"])
    if after["graph"] != "behind":  # this save's work went through: older work left undone can run now
        flows.catch_up_soon()
    return {**bill, "flags": bill["flags"] + after["flags"], "matched_card_lines": after["matched"],
            "graph": after["graph"]}


@router.get("/bills")
def bills(person_id: str | None = None, month: str | None = Query(None), category: str | None = None,
          caller: access.Caller = Depends(READ)):
    caller.check_person(person_id)
    try:
        return service.bills(person_id, month, category, people=caller.people)
    except service.Refused as error:
        refused(error.reason, error.status)


@router.get("/bills/{bill_id}/photo")
def photo(bill_id: str, caller: access.Caller = Depends(READ)):
    try:
        caller.check_person(service.bill_person(bill_id))
        return Response(service.photo(bill_id), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except service.Refused as error:
        refused(error.reason, error.status)
