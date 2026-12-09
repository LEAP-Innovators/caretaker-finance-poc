"""The demo reset (scripts/demo_reset.py): the state the demo script starts from, made from the seed; setting the
data in use aside first, putting it back, and what is refused."""
import pytest

from app import db
from scripts import demo_reset

WORKSPACE = "/reconcile/workspace?person_id=p_a&month=2026-11"


def kept_schemas() -> set[str]:
    with db.session() as conn:
        return {r["nspname"] for r in conn.execute(
            "select nspname from pg_namespace where nspname like 'kept\\_%'").fetchall()}


@pytest.fixture
def kept(client):
    """The kept schemas a test makes are dropped after it."""
    before = kept_schemas()
    yield
    for name in kept_schemas() - before:
        db.drop_schema(name)


def rehearse(client) -> None:
    """What a rehearsal leaves behind: one more exception settled, and a chat."""
    flag = next(f for f in client.get(WORKSPACE).json()["flags"] if f["kind"] == "choose_match")
    client.post(f"/reconcile/flags/{flag['id']}/choose", json={"bill_id": flag["options"][0]["bill_id"]})
    client.post("/chat", json={"question": "How much did Agnes spend in November?", "person_id": "p_a"})


def counts() -> dict:
    with db.session() as conn:
        return {table: conn.execute(f"select count(*) as n from {table}").fetchone()["n"]
                for table in ("people", "statements", "card_lines", "flags", "chats")}


def test_build_makes_the_state_the_demo_script_starts_from(client):
    space = demo_reset.build(client)

    assert (space["lines"], space["reconciled"], len(space["flags"])) == (13, 9, 4)
    assert space["card_cents"] - space["reconciled_cents"] == 23871  # the four exceptions: $238.71
    # The script's step 2: "4 exceptions and 1 spending variance to review", the variance being Pharmacy.
    review = client.get("/anomalies/review?person_id=p_a&month=2026-11").json()
    assert review["answer"].startswith("4 exceptions and 1 spending variance to review")
    assert [s["category"] for s in client.get("/anomalies?person_id=p_a&month=2026-11").json()["spikes"]] == ["pharmacy"]


def test_build_can_run_again(client):
    demo_reset.build(client)
    before = client.get("/bills?person_id=p_a&month=2026-11").json()

    demo_reset.build(client)

    assert client.get("/bills?person_id=p_a&month=2026-11").json() == before


def test_set_aside_keeps_what_people_did_and_the_seed_is_loaded_again(client, kept):
    demo_reset.build(client)
    rehearse(client)
    used = counts()

    name, moved = demo_reset.set_aside()

    assert {"people", "bills", "card_lines", "flags", "statements", "chats"} <= set(moved)
    assert demo_reset.reseed() == 70
    assert counts() == {"people": 10, "statements": 0, "card_lines": 0, "flags": 0, "chats": 0}
    with db.session() as conn:  # nothing was deleted: the used data is whole in the kept schema
        assert {table: conn.execute(f'select count(*) as n from "{name}".{table}').fetchone()["n"]
                for table in used} == used


def test_the_whole_reset_gives_the_demo_state_again(client, kept):
    demo_reset.build(client)
    rehearse(client)
    assert client.get(WORKSPACE).json()["reconciled"] == 10

    demo_reset.set_aside()
    demo_reset.reseed()
    space = demo_reset.build(client)

    assert (space["reconciled"], len(space["flags"])) == (9, 4)


def test_put_back_brings_the_used_data_back_and_keeps_what_it_replaces(client, kept):
    demo_reset.build(client)
    rehearse(client)
    used = counts()
    name, _ = demo_reset.set_aside()
    demo_reset.reseed()
    demo_reset.build(client)
    after_reset = counts()

    replaced = demo_reset.put_back(name)

    assert counts() == used and client.get(WORKSPACE).json()["reconciled"] == 10
    assert name not in kept_schemas() and replaced in kept_schemas()
    with db.session() as conn:
        assert {table: conn.execute(f'select count(*) as n from "{replaced}".{table}').fetchone()["n"]
                for table in after_reset} == after_reset


def test_put_back_refuses_a_name_that_is_not_a_kept_schema(client, kept):
    before = counts()

    for name in ("public", "kept_20260101t000000z", 'x"; drop schema public cascade; --'):
        with pytest.raises(SystemExit, match="Nothing was changed"):
            demo_reset.put_back(name)

    assert counts() == before and kept_schemas() == set()


def test_set_aside_refuses_a_database_whose_residents_are_not_the_seeds(client, kept):
    with db.session() as conn:
        conn.execute("update people set name = 'A Real Person' where id = 'p_a'")

    with pytest.raises(SystemExit, match="Nothing was changed"):
        demo_reset.set_aside()

    assert counts()["people"] == 10 and kept_schemas() == set()


def test_a_read_that_meets_a_closing_connection_is_sent_again():
    """The second reset on live built the demo state, then stopped while waiting for the policies: the app closes a
    connection left idle for 5 seconds, the wait asked every 5 seconds, and one read met the closing connection."""
    import requests

    class Answer:
        status_code = 200

    http = demo_reset.Hosted("http://app.test")
    asked = []

    def closes_once(url, **_):
        asked.append(url)
        if len(asked) == 1:
            raise requests.ConnectionError("Remote end closed connection without response")
        return Answer()
    http.http.get = closes_once
    assert http.get("/safe/documents").status_code == 200 and asked == ["http://app.test/safe/documents"] * 2

    # A connection that stays closed is still reported: one more try, no more.
    asked.clear()

    def stays_closed(url, **_):
        asked.append(url)
        raise requests.ConnectionError("refused")
    http.http.get = stays_closed
    with pytest.raises(requests.ConnectionError):
        http.get("/safe/documents")
    assert len(asked) == 2

    # A change is never sent twice.
    http.http.post = stays_closed
    asked.clear()
    with pytest.raises(requests.ConnectionError):
        http.post("/statements/import")
    assert len(asked) == 1
