"""The PoC app: one FastAPI app, three parts, one page.

    .venv/Scripts/python -m uvicorn app.main:app --port 8080     then open http://127.0.0.1:8080

On first start the database is created and filled with the seed data (seed/seed.json), so the demo starts the same way
every time. Delete data/poc.db to start again. Keys and settings come from .env (copy .env.example).
With TEMPORAL_ADDRESS set, the Temporal worker for every part starts with the app (app/worker.py), and with NEO4J_URI
set the whole graph is written again (app/graph.py) as a workflow that the app does not wait for.
Agents use the same parts as MCP tools at /mcp/ (app/mcp_server.py).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import db, env, graph, llm, mcp_server, seed_loader, temporal, worker
from .flows import service as flows
from .receipts.routes import router as receipts_router
from .reconcile.routes import router as reconcile_router
from .summarizer.routes import router as summarizer_router

WEB = Path(__file__).with_name("web")


@asynccontextmanager
async def lifespan(_app):
    env.load()
    db.init()
    seed_loader.load_if_empty()
    stop = asyncio.Event()
    steps = asyncio.create_task(worker.serve(stop)) if worker.in_app() else None
    await flows.sync_graph_at_start()
    flows.catch_up_soon()  # follow-up work a stop or an outage left undone
    async with mcp_server.mount.running():
        yield
    flows.stop_catching_up()
    stop.set()
    if steps:
        await asyncio.wait_for(steps, 20)
    temporal.forget()
    graph.forget()


app = FastAPI(title="Caretaker Finance PoC", lifespan=lifespan)
app.include_router(receipts_router)
app.include_router(reconcile_router)
app.include_router(summarizer_router)


@app.get("/people")
def people():
    with db.session() as conn:
        return conn.execute("""select p.id, p.name, p.fund_type, c.id as caretaker_id, c.name as caretaker
                               from people p join caretakers c on c.id = p.caretaker_id order by p.name""").fetchall()


@app.get("/health")
def health():
    return {"ok": True, "workflows": "temporal" if temporal.on() else "in the app (offline)",
            "model_gateway": "on" if llm.on() else "off", "graph": "neo4j" if graph.on() else "off"}


@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/web", StaticFiles(directory=WEB), name="web")
app.mount("/mcp", mcp_server.mount, name="mcp")
