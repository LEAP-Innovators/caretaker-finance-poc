"""Receipt Scanning endpoints (spec section 4)."""
from __future__ import annotations

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from . import categories, reading, service

router = APIRouter(tags=["receipts"])

READER_DOWN = {"receipt_reader_unavailable", "reader_off"}


def refused(reason: str, status: int):
    raise HTTPException(status_code=status, detail=reason)


@router.get("/receipts/categories")
def category_list():
    return list(categories.CATEGORIES)


@router.post("/receipts/scan")
async def scan(photo: UploadFile = File(...), person_id: str = Form(...)):
    data = await photo.read(reading.MAX_IMAGE_BYTES + 1)
    try:
        return await run_in_threadpool(service.scan, data, person_id)
    except service.Refused as error:
        refused(error.reason, error.status)
    except reading.ScanFailure as failure:
        refused(failure.reason, 503 if failure.reason in READER_DOWN else 400)


@router.post("/receipts/{draft_id}/save")
def save(draft_id: str, body: dict = Body(...)):
    try:
        return service.save(draft_id, body)
    except service.Refused as error:
        refused(error.reason, error.status)


@router.get("/bills")
def bills(person_id: str | None = None, month: str | None = Query(None), category: str | None = None):
    try:
        return service.bills(person_id, month, category)
    except service.Refused as error:
        refused(error.reason, error.status)


@router.get("/bills/{bill_id}/photo")
def photo(bill_id: str):
    try:
        return Response(service.photo(bill_id), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except service.Refused as error:
        refused(error.reason, error.status)
