"""Optional shared demo sign-in. Enabled by DEMO_SESSION_SECRET."""
import hashlib
import hmac
import os
import time
from collections import defaultdict
from pathlib import Path

import bcrypt
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

COOKIE = "ndc_session"
UNAVAILABLE = "Sign-in is not set up yet. Contact your workspace administrator."
attempts = defaultdict(list)


def signature(value):
    return hmac.new(os.environ["DEMO_SESSION_SECRET"].encode(), value.encode(), hashlib.sha256).hexdigest()


def valid(token):
    try:
        expiry, signed = token.split(".", 1)
        return int(expiry) > time.time() and hmac.compare_digest(signature(expiry), signed)
    except (ValueError, AttributeError):
        return False


def to_login(path: str) -> str:
    """The sign-in page's address from `path`, relative: the app may be served under a gateway's path
    (/qa/caretaker/...), which it never sees, so "/login" would leave it. From "/" or "/people" it is "login", from
    "/reconcile/workspace" it is "../login"."""
    return "../" * (path.count("/") - 1) + "login"


def install(app):
    @app.middleware("http")
    async def gate(request: Request, call_next):
        if not os.environ.get("DEMO_SESSION_SECRET"):
            return await call_next(request)
        path = request.url.path
        if path in ("/login", "/logout", "/health/live", "/health/ready", "/web/theme.js") or valid(request.cookies.get(COOKIE)):
            response = await call_next(request)
            # Pages and data are never kept. The page's own scripts and styles are kept but checked every time
            # (a 304 when unchanged), so a reload on a slow phone does not download them all again.
            static = path.startswith("/web/") and response.status_code in (200, 304)
            response.headers["Cache-Control"] = "private, no-cache" if static else "no-store"
            return response
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(to_login(path), status_code=303)
        return JSONResponse({"detail": "sign_in_required"}, status_code=401)

    @app.get("/login")
    def login_page():
        return FileResponse(Path(__file__).parent / "web/login.html", headers={"Cache-Control": "no-store"})

    @app.post("/login")
    async def login(request: Request):
        # Both settings or no sign-in: a host that set the session secret but no password hash (live, 8 Dec) answered
        # every sign-in with a server error.
        # Stripped: a secret store may hand the hash over with a newline at its end, which is then no bcrypt hash.
        hashed = os.environ.get("DEMO_PASSWORD_HASH", "").strip()
        if not os.environ.get("DEMO_SESSION_SECRET") or not hashed:
            return JSONResponse({"detail": UNAVAILABLE}, status_code=503)
        address = request.client.host
        now = time.time()
        attempts[address] = [t for t in attempts[address] if now-t < 300]
        if len(attempts[address]) >= 10:
            return JSONResponse({"detail": "Too many attempts. Try again in five minutes."}, status_code=429)
        attempts[address].append(now)
        try:
            body = await request.json()
        except ValueError:  # not JSON (a plain form, an empty or broken body): refused like a wrong password
            body = None
        body = body if isinstance(body, dict) else {}
        username, password = body.get("username"), body.get("password")
        correct = isinstance(username, str) and isinstance(password, str) and len(password.encode()) <= 72
        # As bytes: compare_digest refuses a str with letters outside ASCII ("José"), which would be a server error.
        correct = correct and hmac.compare_digest(username.encode(), os.environ.get("DEMO_USERNAME", "demo").encode())
        try:
            correct = correct and bcrypt.checkpw(password.encode(), hashed.encode())
        except ValueError:  # the setting is not a bcrypt hash (a placeholder left in the secret store)
            return JSONResponse({"detail": UNAVAILABLE}, status_code=503)
        if not correct:
            return JSONResponse({"detail": "Check your username and password."}, status_code=401)
        attempts.pop(address, None)
        expiry = str(int(now)+28800)
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE, expiry+"."+signature(expiry), max_age=28800, secure=True,
                            httponly=True, samesite="strict", path="/")
        return response

    @app.post("/logout")
    def logout():
        response = RedirectResponse("login", status_code=303)  # relative, as to_login
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return response
