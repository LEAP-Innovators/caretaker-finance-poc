"""What a host needs from the app (docs/HOSTING.md): health checks, a page that works under a gateway path, and an image
that runs locked down and never carries a key."""
import re

from .conftest import ROOT

WEB = ROOT / "app" / "web"


def test_live_and_ready_answer(client):
    assert client.get("/health/live").json() == {"ok": True}
    assert client.get("/health/ready").json() == {"ok": True}


def test_every_answer_carries_the_security_headers(client):
    """The page, a script, data, a refusal: none may be framed by another site or sniffed as another type."""
    for reply in (client.get("/"), client.get("/web/shell.js"), client.get("/people"),
                  client.get("/bills?person_id=p_a")):  # the last has no caller: refused
        assert reply.headers["x-content-type-options"] == "nosniff", reply.url
        assert reply.headers["x-frame-options"] == "SAMEORIGIN", reply.url
        assert reply.headers["content-security-policy"] == "frame-ancestors 'self'", reply.url
        assert reply.headers["referrer-policy"] == "same-origin", reply.url


def test_not_ready_while_temporal_cannot_be_used(client, monkeypatch):
    from app import temporal
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_TLS", "maybe")  # a setting that cannot work: refused without dialling anything
    temporal.forget()
    try:
        reply = client.get("/health/ready")
    finally:
        temporal.forget()
    assert (reply.status_code, reply.json()) == (503, {"ok": False, "waiting_for": ["workflows"]})


def test_the_page_uses_only_relative_links_so_it_works_under_a_gateway_path():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r'(?:href|src)="/(?!/)', page)
    assert 'location.pathname.endsWith("/")' in page  # /qa/caretaker becomes /qa/caretaker/ before anything loads
    shell = (WEB / "shell.js").read_text(encoding="utf-8")
    assert "fetch(new URL(path.replace(/^\\//, \"\"), document.baseURI)" in shell
    for script in WEB.glob("*.js"):
        assert "fetch(" not in script.read_text(encoding="utf-8") or script.name == "shell.js", script.name


def test_the_image_runs_locked_down_and_never_carries_a_key():
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^USER 1654:1654$", docker, re.M) and "EXPOSE 8080" in docker
    assert "COPY --from=test" in docker  # the image is only built after the tests passed
    for setting in ("PHOTO_DIR=/tmp/", "READ_CACHE=/tmp/", "HOME=/tmp"):
        assert setting in docker  # a read-only disk: everything written goes under /tmp
    assert "DATABASE_URL" not in docker.split("FROM base AS app", 1)[1]  # the database's address is a secret
    assert "GRAPH_NAME=caretaker_graph" in docker
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert ".env" in ignored and "data/" in ignored


def test_the_aks_deploy_gives_the_app_both_sign_in_settings():
    """Live, 8 Dec: the deploy passed the session secret but no password hash, so nobody could sign in."""
    from pathlib import Path
    values = (Path(__file__).parent.parent / "deploy" / "values" / "bloomos-qa.yaml").read_text(encoding="utf-8")
    assert "  DEMO_SESSION_SECRET: " in values and "  DEMO_PASSWORD_HASH: " in values
