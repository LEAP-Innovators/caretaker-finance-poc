def test_demo_login(monkeypatch):
    import os,bcrypt
    monkeypatch.setenv("DEMO_SESSION_SECRET","test-session-secret")
    monkeypatch.setenv("DEMO_PASSWORD_HASH",bcrypt.hashpw(b"example",bcrypt.gensalt()).decode())
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.login import install
    app=FastAPI();install(app)
    @app.get("/")
    def home():return {"ok":True}
    c=TestClient(app,base_url="https://test")
    assert c.get("/").status_code==401
    assert c.get("/login").status_code==200
    assert c.post("/login",json={"username":"demo","password":"wrong"}).status_code==401
    r=c.post("/login",json={"username":"demo","password":"example"})
    assert r.status_code==200 and "HttpOnly" in r.headers["set-cookie"]
    assert c.get("/").status_code==200
    c.post("/logout")
    assert c.get("/").status_code==401
    print("login, password rejection, session cookie and logout passed")


def test_signed_in_pages_are_never_kept_but_scripts_are_checked_not_downloaded_again(monkeypatch, tmp_path):
    import bcrypt
    monkeypatch.setenv("DEMO_SESSION_SECRET", "test-session-secret")
    monkeypatch.setenv("DEMO_PASSWORD_HASH", bcrypt.hashpw(b"example", bcrypt.gensalt()).decode())
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from fastapi.testclient import TestClient
    from app.login import install
    (tmp_path / "shell.js").write_text("// the page's script", encoding="utf-8")
    app = FastAPI(); install(app)

    @app.get("/bills")
    def bills(): return []

    app.mount("/web", StaticFiles(directory=tmp_path), name="web")
    c = TestClient(app, base_url="https://test")
    assert c.post("/login", json={"username": "demo", "password": "example"}).status_code == 200
    assert c.get("/bills").headers["cache-control"] == "no-store"  # data never stays in the browser
    first = c.get("/web/shell.js?v=1")
    assert first.headers["cache-control"] == "private, no-cache"  # kept, but checked every time
    again = c.get("/web/shell.js?v=1", headers={"if-none-match": first.headers["etag"]})
    assert again.status_code == 304


def test_a_sign_in_that_is_not_json_is_refused_not_an_error(monkeypatch):
    import bcrypt
    monkeypatch.setenv("DEMO_SESSION_SECRET", "test-session-secret")
    monkeypatch.setenv("DEMO_PASSWORD_HASH", bcrypt.hashpw(b"example", bcrypt.gensalt()).decode())
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.login import install
    app = FastAPI(); install(app)
    c = TestClient(app, base_url="https://test", raise_server_exceptions=False)
    for body in ({"data": "username=demo&password=example"}, {"json": ["demo", "example"]}, {"content": b"{"}):
        r = c.post("/login", **body)
        assert r.status_code == 401 and r.json()["detail"] == "Check your username and password.", body


def test_signing_in_works_under_a_gateway_path(monkeypatch):
    """Live, 8 Dec: served under /qa/caretaker/ (a path the app never sees), the sign-in sent the browser to /login
    on the gateway's own root, a 404. Every sign-in address is relative, like the rest of the page."""
    from pathlib import Path

    import bcrypt
    monkeypatch.setenv("DEMO_SESSION_SECRET", "test-session-secret")
    monkeypatch.setenv("DEMO_PASSWORD_HASH", bcrypt.hashpw(b"example", bcrypt.gensalt()).decode())
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.login import install, to_login
    app = FastAPI()
    install(app)
    c = TestClient(app, base_url="https://test", follow_redirects=False)
    page = {"accept": "text/html"}
    assert c.get("/", headers=page).headers["location"] == "login"
    assert c.get("/people", headers=page).headers["location"] == "login"
    assert c.get("/reconcile/workspace", headers=page).headers["location"] == "../login"
    assert c.get("/temporal/", headers=page).headers["location"] == "../login"
    assert to_login("/safe/documents/safe_1/original") == "../../../login"
    assert c.post("/logout").headers["location"] == "login"
    web = Path(__file__).parent.parent / "app" / "web"
    login = (web / "login.html").read_text(encoding="utf-8")
    assert 'src="/' not in login and "fetch('/" not in login and "replace('/')" not in login
    assert 'action="/' not in (web / "index.html").read_text(encoding="utf-8")


def test_a_sign_in_with_no_password_hash_set_is_unavailable_not_a_server_error(monkeypatch):
    """Live, 8 Dec: the host set the session secret but no password hash; every sign-in was a server error and the
    page showed "Unexpected token ... is not valid JSON"."""
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.login import UNAVAILABLE, install
    monkeypatch.setenv("DEMO_SESSION_SECRET", "test-session-secret")
    app = FastAPI()
    install(app)
    c = TestClient(app, base_url="https://test", raise_server_exceptions=False)
    for hashed in (None, "", "SET-MANUALLY"):  # not set, empty, a placeholder that is no bcrypt hash
        if hashed is None:
            monkeypatch.delenv("DEMO_PASSWORD_HASH", raising=False)
        else:
            monkeypatch.setenv("DEMO_PASSWORD_HASH", hashed)
        r = c.post("/login", json={"username": "demo", "password": "example"})
        assert r.status_code == 503 and r.json()["detail"] == UNAVAILABLE, hashed
    page = (Path(__file__).parent.parent / "app" / "web" / "login.html").read_text(encoding="utf-8")
    assert "JSON.parse" in page and "response.json()" not in page  # an answer that is not JSON is read as text


def test_a_password_hash_with_a_newline_at_its_end_still_signs_in(monkeypatch):
    """Live, 8 Dec: the hash came from the secret store with a newline after it."""
    import bcrypt
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.login import install
    monkeypatch.setenv("DEMO_SESSION_SECRET", "test-session-secret")
    monkeypatch.setenv("DEMO_PASSWORD_HASH", bcrypt.hashpw(b"example", bcrypt.gensalt()).decode() + "\n")
    app = FastAPI()
    install(app)
    c = TestClient(app, base_url="https://test")
    assert c.post("/login", json={"username": "demo", "password": "example"}).status_code == 200
    assert c.post("/login", json={"username": "demo", "password": "wrong"}).status_code == 401
