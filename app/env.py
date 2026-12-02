"""Local settings from the .env file in the project folder (see .env.example).

ENV_FILE points somewhere else (the tests point it at nothing). A value already set in the environment wins over the file, so a setting given on the command line is never replaced.
Values are never printed or logged.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(path: Path | None = None) -> list[str]:
    """Reads NAME=value lines into the environment; returns the names it set (never the values)."""
    path = path or Path(os.environ.get("ENV_FILE") or ROOT / ".env")
    if not path.is_file():
        return []
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and value and not os.environ.get(name):
            os.environ[name] = value
            names.append(name)
    return names
