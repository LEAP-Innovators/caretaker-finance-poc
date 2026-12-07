"""Fills .env with what the local platform needs: random passwords for this machine and the app's local settings.

    .venv/Scripts/python -m scripts.local_env

Only names that are missing are added; nothing already in .env is changed. Values are never printed.
"""
from __future__ import annotations

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

GENERATED = {
    "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(24),
    "CLICKHOUSE_PASSWORD": lambda: secrets.token_urlsafe(24),
    "MINIO_PASSWORD": lambda: secrets.token_urlsafe(24),
    "REDIS_PASSWORD": lambda: secrets.token_urlsafe(24),
    "LANGFUSE_SALT": lambda: secrets.token_urlsafe(24),
    "LANGFUSE_ENCRYPTION_KEY": lambda: secrets.token_hex(32),
    "LANGFUSE_NEXTAUTH_SECRET": lambda: secrets.token_urlsafe(32),
    "LANGFUSE_PUBLIC_KEY": lambda: "pk-lf-" + secrets.token_hex(16),
    "LANGFUSE_SECRET_KEY": lambda: "sk-lf-" + secrets.token_hex(16),
    "LANGFUSE_LOGIN_PASSWORD": lambda: secrets.token_urlsafe(12),
    "LITELLM_KEY": lambda: "sk-" + secrets.token_hex(16),
    "APP_DB_PASSWORD": lambda: secrets.token_urlsafe(24),
}

SETTINGS = {
    "TEMPORAL_ADDRESS": "localhost:7233",
    "TEMPORAL_NAMESPACE": "caretaker-poc",
    "LITELLM_URL": "http://localhost:4000",
    "MODEL": "poc-model",
    "EMBED_MODEL": "poc-embed",
    "GRAPH_NAME": "caretaker_graph",
}


def present(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {line.split("=", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()
            if "=" in line and not line.lstrip().startswith("#")}


def _value(path: Path, name: str) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip()
    return ""


def fill(path: Path = ROOT / ".env") -> list[str]:
    have = present(path)
    made = {name: make() for name, make in GENERATED.items() if name not in have}
    lines = [f"{name}={value}" for name, value in made.items()]
    lines += [f"{name}={value}" for name, value in SETTINGS.items() if name not in have]
    if "DATABASE_URL" not in have:  # the app's database in docker compose (app-db), with its password
        password = made.get("APP_DB_PASSWORD") or _value(path, "APP_DB_PASSWORD")
        lines.append(f"DATABASE_URL=postgresql://caretaker:{password}@localhost:5433/caretaker")
    if lines:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if text and not text.endswith("\n"):
            text += "\n"
        path.write_text(text + "\n".join(lines) + "\n", encoding="utf-8")
    return [line.split("=", 1)[0] for line in lines]


if __name__ == "__main__":
    added = fill()
    print("Added to .env: " + (", ".join(added) if added else "nothing, all set"))
    print("Langfuse sign-in: admin@caretaker.local with LANGFUSE_LOGIN_PASSWORD from .env")
