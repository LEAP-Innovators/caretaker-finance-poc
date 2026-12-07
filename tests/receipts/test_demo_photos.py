"""The original photo of each demo receipt (seed_loader.demo_photo): the seed's own photo when it has one, else its
printed lines drawn the same way; stored the first time it is opened. No photo is ever made for another receipt."""
import hashlib
import io
import json
from pathlib import Path

from PIL import Image

from app import db, seed_loader
from app.receipts import printed

SEED = Path(__file__).resolve().parents[2] / "seed"


def test_the_shared_drawer_draws_the_seed_photos_byte_for_byte():
    labelled = json.loads((SEED / "labelled.json").read_text(encoding="utf-8"))
    bills = {b["id"]: b for b in json.loads((SEED / "seed.json").read_text(encoding="utf-8"))["bills"]}
    case = next(c for c in labelled if c["photo"].removeprefix("labelled_").removesuffix(".jpg") in bills)
    bill = bills[case["photo"].removeprefix("labelled_").removesuffix(".jpg")]
    assert hashlib.sha256(printed.photo(printed.lines(bill))).hexdigest() == case["sha256"]


def test_every_demo_receipt_shows_its_original_photo_and_keeps_it(client):
    with db.session() as conn:
        ids = [r["id"] for r in conn.execute("select id from bills where photo_path is null order by id")]
    assert len(ids) >= 70
    kept = next(i for i in ids if (SEED / "photos" / f"labelled_{i}.jpg").exists())
    drawn = next(i for i in ids if not (SEED / "photos" / f"labelled_{i}.jpg").exists())
    first = client.get(f"/bills/{kept}/photo")
    assert first.status_code == 200 and first.content == (SEED / "photos" / f"labelled_{kept}.jpg").read_bytes()
    picture = client.get(f"/bills/{drawn}/photo")
    bill = seed_loader.demo_bill(drawn)
    assert picture.content == printed.photo(printed.lines(bill))
    assert Image.open(io.BytesIO(picture.content)).size[0] == 900
    with db.session() as conn:
        assert conn.execute("select photo_path from bills where id = ?", (drawn,)).fetchone()["photo_path"] == f"seed_{drawn}"
    assert client.get(f"/bills/{drawn}/photo").content == picture.content  # the stored one from now on


def test_a_receipt_that_is_not_a_demo_one_never_gets_a_made_up_photo(client):
    with db.session() as conn:
        conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents, status,
                        created_at) values ('b_nophoto01', 'p_a', 'c_1', 'Kroger', '2026-11-20', 500, 0, 'saved', ?)""",
                     (db.now(),))
    missing = client.get("/bills/b_nophoto01/photo")
    assert (missing.status_code, missing.json()["detail"]) == (404, "photo_not_found")
    assert seed_loader.demo_photo("b_nophoto01") is None


def test_only_the_residents_own_caretaker_sees_the_photo(client):
    assert client.get("/bills/b_0001/photo", headers={"X-Caller": "c_2"}).status_code == 403
