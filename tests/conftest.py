"""A fresh database, photo folder and reader cache per test, filled with the seed data. No Azure, no model."""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
DEMO_PHOTO = ROOT / "seed" / "photos" / "demo_walmart_person_a.jpg"
# The straight-to-Azure model settings (app/llm.py): cleared too, or a test meant to run with no model would call Azure
MODEL_DIRECT = ("UPSTREAM_MODEL", "UPSTREAM_EMBED_MODEL", "UPSTREAM_API_BASE", "UPSTREAM_API_KEY", "EMBED_MODEL")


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
def client(tmp_path, monkeypatch):
    cache = tmp_path / "drafts"
    shutil.copytree(ROOT / "seed" / "drafts", cache)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "poc.db"))
    monkeypatch.setenv("PHOTO_DIR", str(tmp_path / "photos"))
    monkeypatch.setenv("DRAFT_CACHE", str(cache))
    monkeypatch.setenv("READ_CACHE", str(tmp_path / "reads"))
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "no.env"))  # a developer's own .env never reaches the tests
    for name in ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY", "MODEL", "SKIP_SEED", "LITELLM_URL", "LITELLM_KEY",
                 *MODEL_DIRECT, "TEMPORAL_ADDRESS", "NEO4J_URI", "TEMPORAL_API_KEY", "TEMPORAL_TLS", "TEMPORAL_TLS_CA",
                 "TEMPORAL_TLS_CERT", "TEMPORAL_TLS_KEY", "TEMPORAL_TLS_SERVER_NAME", "TEMPORAL_MAKE_ENDPOINTS",
                 "TEMPORAL_QUEUE_PREFIX"):
        monkeypatch.delenv(name, raising=False)
    from app.main import app
    with TestClient(app, headers={"X-Caller": "s_1"}) as test_client:  # an admin; tests/test_access.py covers roles
        yield test_client


def scan(client, photo=DEMO_PHOTO, person_id="p_a"):
    data = photo.read_bytes() if isinstance(photo, Path) else photo
    return client.post("/receipts/scan", data={"person_id": person_id}, files={"photo": ("bill.jpg", data, "image/jpeg")})


def checked(draft, **changes):
    """The draft as a person saves it: every item given a category."""
    body = {key: draft[key] for key in ("shop", "bill_date", "total_cents", "tax_cents")}
    body["items"] = [{**item, "category": item["category"] or "groceries"} for item in draft["items"]]
    return {**body, **changes}
