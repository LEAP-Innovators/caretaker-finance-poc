"""The PoC app: one FastAPI app, three parts, one page.

    .venv/Scripts/python -m uvicorn app.main:app --port 8080     then open http://127.0.0.1:8080

The database is PostgreSQL (DATABASE_URL, app/db.py). On first start its tables are made and filled with the seed
data (seed/seed.json), so the demo starts the same way every time. Keys and settings come from .env (copy .env.example).
With TEMPORAL_ADDRESS set, the Temporal worker for every part starts with the app (app/worker.py), and with GRAPH_NAME
set the whole graph is written again (app/graph.py, Apache AGE in the same database) as a workflow that the app does
not wait for.
Agents use the same parts as MCP tools at /mcp/ (app/mcp_server.py). SAFE, the policies with cited answers, has
its own at /safe/mcp/ (app/safe); the company policies it starts with are read in when the app starts.
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db, env, graph, llm, mcp_server, seed_loader, temporal, tracing, vocabulary, worker
from .anomalies import router as anomalies_router
from .balances import router as balances_router
from .feedback import router as feedback_router
from .reports import router as reports_router
from .flows import service as flows
from .receipts.routes import router as receipts_router
from .reconcile.routes import router as reconcile_router
from .safe import flow as safe_flow, mcp as safe_mcp, service as safe, storage as safe_storage
from .safe.routes import router as safe_router
from .summarizer.routes import router as summarizer_router

WEB = Path(__file__).with_name("web")


@asynccontextmanager
async def lifespan(_app):
    env.load()
    db.init()
    seed_loader.load_if_empty()
    seed_loader.load_history()
    seed_loader.load_balances()
    stop = asyncio.Event()
    steps = asyncio.create_task(worker.serve(stop)) if worker.in_app() else None
    await flows.sync_graph_at_start()
    flows.catch_up_soon()  # follow-up work a stop or an outage left undone
    await safe_flow.read_later(safe.load_seed())
    async with mcp_server.mount.running(), safe_mcp.mount.running():
        yield
    flows.stop_catching_up()
    stop.set()
    if steps:
        await asyncio.wait_for(steps, 20)
    temporal.forget()
    graph.forget()
    db.close()


app = FastAPI(title="NDC Assist", lifespan=lifespan)
from .login import install
install(app)
from .limits import BodyLimit
app.add_middleware(BodyLimit)  # upload sizes, before any form is read (app/limits.py)

# Every answer, the sign-in page and refusals included: no other site may frame the app (clickjacking), a file is
# never run as some other type than it is served as, and links out do not carry the app's addresses.
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
                    "Content-Security-Policy": "frame-ancestors 'self'", "Referrer-Policy": "same-origin"}


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


app.include_router(receipts_router)
app.include_router(reconcile_router)
app.include_router(summarizer_router)
app.include_router(anomalies_router)
app.include_router(reports_router)
app.include_router(feedback_router)
app.include_router(balances_router)
app.include_router(vocabulary.router)
app.include_router(safe_router)


@app.get("/people")
def people():
    with db.session() as conn:
        return conn.execute("""select p.id, p.name, p.fund_type, c.id as caretaker_id, c.name as caretaker
                               from people p join caretakers c on c.id = p.caretaker_id order by p.name""").fetchall()


@app.get("/health")
def health():
    return {"ok": True, "workflows": "temporal" if temporal.on() else "in the app (offline)",
            "model": llm.route(), "graph": "age" if graph.on() else "off",
            "search": "on" if llm.embeds() else "off", "tracing": "langfuse" if tracing.on() else "off",
            "policies": safe_storage.where(),
            # Receipt photos: in the private Azure container, or on this machine's disk (PHOTO_DIR), which must be
            # one that lasts (a volume, not a container's own disk) for the photos to outlive a restart.
            "photos": "azure blob" if os.environ.get("RECEIPT_CONTAINER_URL") else "this machine"}


@app.get("/health/live")
def health_live():
    """The process answers (a hosting platform restarts it when this fails)."""
    return {"ok": True}


@app.get("/health/ready")
async def health_ready():
    """Ready for people: the database opens and, when work runs on Temporal, the server is reachable."""
    waiting = []
    try:
        with db.session() as conn:
            conn.execute("select 1").fetchone()
    except Exception:  # noqa: BLE001 (any failure means not ready)
        waiting.append("database")
    if temporal.on():
        try:
            await temporal.client()
        except temporal.Refused:
            waiting.append("workflows")
    if waiting:
        return JSONResponse({"ok": False, "waiting_for": waiting}, status_code=503)
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/web", StaticFiles(directory=WEB), name="web")
app.mount("/mcp", mcp_server.mount, name="mcp")
app.mount("/safe/mcp", safe_mcp.mount, name="safe-mcp")


class McpWithoutTheLastSlash:
    """An agent is usually given /mcp or /safe/mcp with no slash at the end. Answered there, not with a redirect:
    behind a gateway the redirect names an http:// address under the name the app sees, which no client can follow."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] in ("/mcp", "/safe/mcp"):
            scope = {**scope, "path": scope["path"] + "/", "raw_path": scope["path"].encode() + b"/"}
        await self.inner(scope, receive, send)


app.add_middleware(McpWithoutTheLastSlash)
