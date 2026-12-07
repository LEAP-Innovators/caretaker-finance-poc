"""A fresh database schema, photo folder and reader cache per test, filled with the seed data. No Azure, no model.

The tests need PostgreSQL with Apache AGE: TEST_DATABASE_URL, else DATABASE_URL, else DATABASE_URL from this
machine's .env (docker compose starts one; scripts.local_env writes its address). Each test works in a schema (and a
graph) of its own, dropped after it, so the database's real tables are never touched."""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from evals import database as test_database

ROOT = Path(__file__).resolve().parent.parent
DEMO_PHOTO = ROOT / "seed" / "photos" / "demo_walmart_person_a.jpg"
# The straight-to-Azure model settings (app/llm.py): cleared too, or a test meant to run with no model would call Azure
MODEL_DIRECT = ("UPSTREAM_MODEL", "UPSTREAM_EMBED_MODEL", "UPSTREAM_API_BASE", "UPSTREAM_API_KEY", "EMBED_MODEL")
# Settings no test may pick up from the machine it runs on.
CLEARED = ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY", "MODEL", "SKIP_SEED", "LITELLM_URL", "LITELLM_KEY", *MODEL_DIRECT,
           "TEMPORAL_ADDRESS", "GRAPH_NAME", "TEMPORAL_API_KEY", "TEMPORAL_TLS", "TEMPORAL_TLS_CA",
           "TEMPORAL_TLS_CERT", "TEMPORAL_TLS_KEY", "TEMPORAL_TLS_SERVER_NAME", "TEMPORAL_MAKE_ENDPOINTS",
           "TEMPORAL_QUEUE_PREFIX", "SAFE_CONTAINER_URL", "SAFE_STORAGE_CONNECTION_STRING")




LANGFUSE = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_BASE_URL", "LANGFUSE_CONTENT",
            "LANGFUSE_ENVIRONMENT")


@pytest.fixture(autouse=True)
def no_langfuse(monkeypatch):
    """No test sends traces: a developer's own Langfuse keys are cleared, and so is any client a test set up."""
    from app import tracing

    for name in LANGFUSE:
        monkeypatch.delenv(name, raising=False)
    tracing.use(None)
    yield
    tracing.use(None)


@pytest.fixture
def database(monkeypatch):
    """A schema of this test's own in the test database, dropped after the test (with its graph)."""
    from app import db

    chosen = test_database.settings()
    if not chosen:
        pytest.fail(test_database.MISSING)
    for name, value in chosen.items():
        monkeypatch.setenv(name, value)
    with db.scratch_schema("test") as name:
        yield name


@pytest.fixture
def fresh(tmp_path, monkeypatch, database):
    """This test's own data folders and settings, on its own schema."""
    cache = tmp_path / "drafts"
    shutil.copytree(ROOT / "seed" / "drafts", cache)
    monkeypatch.setenv("PHOTO_DIR", str(tmp_path / "photos"))
    monkeypatch.setenv("DRAFT_CACHE", str(cache))
    monkeypatch.setenv("READ_CACHE", str(tmp_path / "reads"))
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "no.env"))  # a developer's own .env never reaches the tests
    monkeypatch.setenv("SAFE_DIR", str(tmp_path / "safe"))
    monkeypatch.setenv("SAFE_SEED", "0")  # the policies are read in only for the tests that ask them (`policies`)
    for name in CLEARED:
        monkeypatch.delenv(name, raising=False)
    return tmp_path




@pytest.fixture
def policies(fresh, monkeypatch):
    """SAFE starts with the seed's company policies, read in before the test goes on. Ask for it before `client`."""
    monkeypatch.setenv("SAFE_SEED", "1")
    yield


@pytest.fixture
def client(fresh):
    from app.main import app
    from app.safe import flow as safe_flow
    with TestClient(app, headers={"X-Caller": "s_1"}) as test_client:  # an admin; tests/test_access.py covers roles
        test_client.portal.call(safe_flow.wait_for_reading)
        yield test_client


@pytest.fixture
def with_graph(fresh, monkeypatch):
    """The graph on, in this test's own schema (<schema>_graph). Ask for it before `client`."""
    monkeypatch.setenv("GRAPH_NAME", "caretaker_graph")
    yield


def scan(client, photo=DEMO_PHOTO, person_id="p_a"):
    data = photo.read_bytes() if isinstance(photo, Path) else photo
    return client.post("/receipts/scan", data={"person_id": person_id}, files={"photo": ("bill.jpg", data, "image/jpeg")})


def checked(draft, **changes):
    """The draft as a person saves it: every item given a category."""
    body = {key: draft[key] for key in ("shop", "bill_date", "total_cents", "tax_cents")}
    body["items"] = [{**item, "category": item["category"] or "groceries"} for item in draft["items"]]
    return {**body, **changes}
