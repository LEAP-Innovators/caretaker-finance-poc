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
