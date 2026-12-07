"""The PostgreSQL (with Apache AGE) the offline evals and the tests run on: TEST_DATABASE_URL, else DATABASE_URL, else
DATABASE_URL from this machine's .env (docker compose starts one; scripts.local_env writes its address). Each eval
works in a schema of its own (app/db.py scratch_schema), so the database's real tables are never touched.
The address is never printed: it holds a password."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MISSING = ("The evals and tests need PostgreSQL with Apache AGE: start it (docker compose up -d app-db) and run "
           "scripts.local_env, or set TEST_DATABASE_URL")


def url() -> str:
    for name in ("TEST_DATABASE_URL", "DATABASE_URL"):
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    file = ROOT / ".env"
    if file.is_file():
        for line in file.read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def ensure() -> None:
    """DATABASE_URL set for this run; RuntimeError with what to do when there is none."""
    found = url()
    if not found:
        raise RuntimeError(MISSING)
    os.environ["DATABASE_URL"] = found
