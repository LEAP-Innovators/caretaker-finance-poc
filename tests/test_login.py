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
