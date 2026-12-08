"""SAFE's endpoints. The caller's id comes in X-Caller, as for every part (app/access.py).

    GET    /safe/documents                  the company's policies
    POST   /safe/documents                  upload (multipart: file, title?; safe:manage); waits for reading
    GET    /safe/documents/{id}             one policy: its sections and the rules each states
    GET    /safe/documents/{id}/file        the original file
    DELETE /safe/documents/{id}             remove (safe:manage)
    POST   /safe/ask       {"question"}     a short cited answer
    GET    /safe/search?q=                  the sections that bear on a question (for agents and the Summarizer)
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from urllib.parse import quote
from starlette.concurrency import run_in_threadpool

from .. import access
from . import flow, reading, service, storage

router = APIRouter(prefix="/safe", tags=["safe"])
READ = access.require("safe:read")
MANAGE = access.require("safe:manage")


def _refused(refused: service.Refused) -> HTTPException:
    return HTTPException(refused.status, {"reason": refused.reason, "message": refused.detail})


@router.get("/documents")
def documents(caller: access.Caller = Depends(READ)):
    return {"documents": service.documents(), "may": {"manage": caller.may("safe:manage")},
            "storage": storage.where()}


@router.post("/documents")
async def upload(file: UploadFile = File(...), title: str = Form(""), caller: access.Caller = Depends(READ)):
    data = await file.read(reading.MAX_BYTES + 1)
    try:
        row = await run_in_threadpool(service.add, caller, data, file.filename or "", title=title,
                                      declared_type=file.content_type)
    except service.Refused as refused:
        raise _refused(refused) from None
    if row["again"] and row["status"] == "ready":
        return {**await run_in_threadpool(flow._current, row["id"]), "again": True}
    # New, failed, or still 'reading' (a reading cut off by a restart): read it now. A reading still running is
    # joined, not started twice (one workflow per document).
    return {**await flow.read_now(row["id"], row["title"]), "again": row["again"]}


@router.get("/documents/{document_id}")
def document(document_id: str, caller: access.Caller = Depends(READ)):
    try:
        return service.document(document_id)
    except service.Refused as refused:
        raise _refused(refused) from None


@router.get("/documents/{document_id}/file")
def original(document_id: str, caller: access.Caller = Depends(READ)):
    try:
        data, kind, name = service.original(document_id)
    except service.Refused as refused:
        raise _refused(refused) from None
    except FileNotFoundError:
        raise HTTPException(404, {"reason": "file_missing", "message": "The original file is not in storage."})
    # Headers are Latin-1: an ASCII name for every browser, and the real name (any language) as filename*.
    plain_name = "".join(c for c in name if c.isascii() and (c.isalnum() or c in "._- "))[:100].strip() or "policy"
    real_name = quote(name[:100], safe="")
    return Response(data, media_type=kind, headers={
        "Content-Disposition": f"inline; filename=\"{plain_name}\"; filename*=UTF-8''{real_name}",
        "X-Content-Type-Options": "nosniff"})


@router.delete("/documents/{document_id}")
def remove(document_id: str, caller: access.Caller = Depends(MANAGE)):
    try:
        service.remove(caller, document_id)
    except service.Refused as refused:
        raise _refused(refused) from None
    return {"removed": document_id}


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@router.post("/ask")
async def ask(body: Question, caller: access.Caller = Depends(READ)):
    try:
        return await run_in_threadpool(service.ask, caller, body.question)
    except service.Refused as refused:
        raise _refused(refused) from None


@router.get("/search")
async def search(q: str, caller: access.Caller = Depends(READ)):
    try:
        found = await run_in_threadpool(service.search, caller, q)
    except service.Refused as refused:
        raise _refused(refused) from None
    return {"sources": [{**s, "cite": service.cite(s)} for s in found["sources"]]}
