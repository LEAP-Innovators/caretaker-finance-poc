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


def _from_file(name: str) -> str:
    file = ROOT / ".env"
    if file.is_file():
        for line in file.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def url() -> str:
    for name in ("TEST_DATABASE_URL", "DATABASE_URL"):
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    return _from_file("DATABASE_URL")


def settings() -> dict[str, str]:
    """What to set for this run: DATABASE_URL, and APP_DB_PASSWORD from .env when the address came from .env too
    (scripts.local_env keeps the password apart from the address). Empty when there is no database."""
    found = url()
    if not found:
        return {}
    chosen = {"DATABASE_URL": found}
    if not any(os.environ.get(name, "").strip() for name in ("TEST_DATABASE_URL", "DATABASE_URL")):
        if not os.environ.get("APP_DB_PASSWORD") and (secret := _from_file("APP_DB_PASSWORD")):
            chosen["APP_DB_PASSWORD"] = secret
    return chosen


def ensure() -> None:
    """DATABASE_URL (and its password, when kept apart) set for this run; RuntimeError with what to do when there is
    none."""
    chosen = settings()
    if not chosen:
        raise RuntimeError(MISSING)
    os.environ.update(chosen)
