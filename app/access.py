"""Permissions, one set per part: each part declares its own, and roles grant them.

    app/<part>/capability.json   the part's permissions (receipts:read, receipts:write, reconcile:..., summarizer:ask,
                                 safe:read, safe:write, safe:manage)
    app/access.json              roles (which permissions, own people or all) and who holds which role

The PoC has no sign-in: the caller's id comes in the X-Caller header (the page sends the picked person's caretaker).
A caretaker acts only for their own people; a fund officer reads everyone and changes nothing.

In a route:
    caller: access.Caller = Depends(access.require("reconcile:write"))
    caller.check_person(person_id)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from fastapi import Header, HTTPException

from . import db

APP = Path(__file__).resolve().parent
PARTS = ("receipts", "reconcile", "summarizer", "safe")


@lru_cache
def permissions() -> dict[str, str]:
    """Every permission key, and the part it belongs to."""
    found = {}
    for part in PARTS:
        for item in json.loads((APP / part / "capability.json").read_text(encoding="utf-8"))["permissions"]:
            found[item["key"]] = part
    return found


@lru_cache
def roles() -> dict:
    data = json.loads((APP / "access.json").read_text(encoding="utf-8"))
    unknown = {p for role in data["roles"].values() for p in role["permissions"]} - set(permissions())
    missing = set(data["callers"].values()) - set(data["roles"])
    if unknown or missing:
        raise RuntimeError(f"access.json names permissions or roles that do not exist: {sorted(unknown | missing)}")
    return data


@dataclass(frozen=True)
class Caller:
    id: str
    role: str
    grants: frozenset[str]
    people: frozenset[str] | None  # None: everyone

    def may(self, permission: str) -> bool:
        return permission in self.grants

    def sees(self, person_id: str) -> bool:
        return self.people is None or person_id in self.people

    def check_person(self, person_id: str | None) -> None:
        if person_id is not None and not self.sees(person_id):
            raise HTTPException(403, "person_not_allowed")


def caller(caller_id: str | None) -> Caller:
    if not caller_id:
        raise HTTPException(401, "caller_needed")
    data = roles()
    role = data["callers"].get(caller_id)
    if role is None:
        raise HTTPException(401, "caller_unknown")
    people = None
    if data["roles"][role]["people"] == "own":
        with db.session() as conn:
            rows = conn.execute("select id from people where caretaker_id = ?", (caller_id,)).fetchall()
        people = frozenset(row["id"] for row in rows)
    return Caller(caller_id, role, frozenset(data["roles"][role]["permissions"]), people)


def require(permission: str):
    """A FastAPI dependency: the caller, who must hold `permission`."""
    if permission not in permissions():
        raise RuntimeError(f"unknown permission {permission}")

    def check(x_caller: str | None = Header(None)) -> Caller:
        found = caller(x_caller)
        if not found.may(permission):
            raise HTTPException(403, "not_allowed")
        return found

    return check
