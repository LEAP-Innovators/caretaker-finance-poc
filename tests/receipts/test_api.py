"""Receipt Scanning through the API: scan, check, save, list. Runs on the seed data and the saved reader answers."""
import io

import pytest
from PIL import Image

from app import db
from tests.conftest import DEMO_PHOTO, checked, scan


def test_seed_is_loaded_once(client):
    assert len(client.get("/people").json()) == 10
    with db.session() as conn:
        bills = conn.execute("select count(*) as n from bills").fetchone()["n"]
    from app import seed_loader
    assert bills > 50 and seed_loader.load_if_empty() == 0


def test_a_mixed_walmart_bill_reads_into_a_draft_with_a_category_per_item(client):
    reply = scan(client)
    assert reply.status_code == 200, reply.text
    draft = reply.json()
    assert (draft["shop"], draft["bill_date"], draft["total_cents"]) == ("Walmart", "2026-11-14", 5273)
    got = {item["description"]: item["category"] for item in draft["items"]}
    assert got["Whole Milk 1 gal"] == "groceries" and got["Ibuprofen 200mg 100ct"] == "pharmacy"
    assert got["Paper Towels 6 roll"] == "household" and got["Toothpaste"] == "personal care"
    assert got["GV Snack Mix"] is None  # unknown words and no model: left for a person
    assert draft["needs_check"] == ["items[6].category"] and draft["possible_duplicate_of"] == []


def test_saving_writes_the_bill_and_items_and_it_shows_in_the_list(client):
    draft = scan(client).json()
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft))
    assert saved.status_code == 200, saved.text
    bill = saved.json()
    assert bill["flags"] == [] and bill["duplicate_of"] is None
    listed = client.get("/bills", params={"person_id": "p_a", "month": "2026-11", "category": "pharmacy"}).json()
    mine = [row for row in listed if row["id"] == bill["id"]]
    assert mine and len(mine[0]["items"]) == 7
    assert client.get(f"/bills/{bill['id']}/photo").content[:2] == b"\xff\xd8"


def test_the_same_bill_again_is_saved_with_a_duplicate_flag(client):
    first = scan(client).json()
    kept = client.post(f"/receipts/{first['draft_id']}/save", json=checked(first)).json()
    second = scan(client).json()
    assert second["possible_duplicate_of"] == [kept["id"]]
    again = client.post(f"/receipts/{second['draft_id']}/save", json=checked(second)).json()
    assert again["duplicate_of"] == kept["id"] and [f["kind"] for f in again["flags"]] == ["duplicate_bill"]
    detail = again["flags"][0]["detail"]  # plain words for the caretaker: the shop and day, never an id
    assert "Walmart receipt from Nov 14" in detail and kept["id"] not in detail
    listed = client.get("/bills", params={"person_id": "p_a"}).json()
    assert [f["kind"] for row in listed if row["id"] == again["id"] for f in row["open_flags"]] == ["duplicate_bill"]
    assert [row["open_flags"] for row in listed if row["id"] == kept["id"]] == [[]]


def test_every_listed_bill_has_its_own_items_only(client):
    listed = client.get("/bills").json()
    with db.session() as conn:
        counts = {r["bill_id"]: r["n"] for r in conn.execute(
            "select bill_id, count(*) as n from bill_items group by bill_id").fetchall()}
        first = conn.execute("select description from bill_items where bill_id = ? order by rowid",
                             (listed[0]["id"],)).fetchall()
    assert len(listed) == 70 + 15 and all(len(row["items"]) == counts[row["id"]] for row in listed)  # 70 November seed bills, 15 earlier (seed/history.json)
    assert [i["description"] for i in listed[0]["items"]] == [r["description"] for r in first]
    assert all("bill_id" not in i for row in listed for i in row["items"])


def test_two_saves_of_one_draft_at_the_same_moment_make_one_bill(client, monkeypatch):
    import threading
    import time
    from app.receipts import duplicates, service
    draft = scan(client).json()
    slow = duplicates.possible_copies

    def possible_copies(*args, **kwargs):  # both saves are inside the check at the same time
        time.sleep(0.3)
        return slow(*args, **kwargs)

    monkeypatch.setattr(duplicates, "possible_copies", possible_copies)
    outcomes = []

    def save():
        try:
            outcomes.append(service.save(draft["draft_id"], checked(draft))["id"])
        except service.Refused as refused:
            outcomes.append(refused.reason)

    threads = [threading.Thread(target=save) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(o.startswith("b_") for o in outcomes) == [False, True] and "draft_already_saved" in outcomes
    with db.session() as conn:
        assert conn.execute("select count(*) as n from bills where photo_path = ?",
                            (draft["draft_id"],)).fetchone()["n"] == 1


def test_a_scan_step_that_is_tried_again_after_keeping_the_photo_still_makes_the_draft(client, monkeypatch):
    from app.receipts import categories, service
    photo = DEMO_PHOTO.read_bytes()
    real = categories.categorize

    def cut_off(*args, **kwargs):
        raise RuntimeError("worker stopped")

    monkeypatch.setattr(categories, "categorize", cut_off)
    with pytest.raises(RuntimeError):
        service.scan(photo, "p_a", draft_id="d_retry")  # the photo is kept, the draft is not written
    monkeypatch.setattr(categories, "categorize", real)
    assert service.scan(photo, "p_a", draft_id="d_retry")["draft_id"] == "d_retry"  # Temporal's retry


def test_a_kept_photo_is_never_replaced_by_a_different_one(tmp_path):
    from app.receipts import reading
    images = reading.LocalImages(tmp_path)
    images.put("d_1", b"first")
    images.put("d_1", b"first")  # the same step again: fine
    with pytest.raises(FileExistsError):
        images.put("d_1", b"other")
    assert images.get("d_1") == b"first"


def test_the_same_bill_for_another_person_is_not_a_duplicate(client):
    first = scan(client).json()
    client.post(f"/receipts/{first['draft_id']}/save", json=checked(first))
    other = scan(client, person_id="p_b").json()
    assert other["possible_duplicate_of"] == []


def test_a_draft_is_saved_once(client):
    draft = scan(client).json()
    assert client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft)).status_code == 200
    again = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft))
    assert (again.status_code, again.json()["detail"]) == (409, "draft_already_saved")


@pytest.mark.parametrize("change,reason", [
    ({"shop": "  "}, "invalid_shop"),
    ({"bill_date": "2026-02-30"}, "invalid_bill_date"),
    ({"bill_date": "2099-01-01"}, "bill_date_in_future"),
    ({"total_cents": -1}, "invalid_total"),
    ({"total_cents": 52.73}, "invalid_total"),
    ({"tax_cents": "5"}, "invalid_tax"),
    ({"items": []}, "invalid_items"),
    ({"items": [{"description": "Milk", "total_cents": 349, "category": "snacks"}]}, "item_category_required"),
    ({"items": [{"description": "Milk", "total_cents": 349, "category": None}]}, "item_category_required"),
    ({"items": [{"description": "Milk", "quantity": "two", "category": "groceries"}]}, "invalid_item_quantity"),
])
def test_every_saved_field_is_checked_again(client, change, reason):
    draft = scan(client).json()
    reply = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft, **change))
    assert (reply.status_code, reply.json()["detail"]) == (422, reason)
    with db.session() as conn:
        assert conn.execute("select saved_bill_id from drafts where id = ?", (draft["draft_id"],)).fetchone()[
            "saved_bill_id"] is None


def test_a_new_photo_needs_the_reader(client, monkeypatch):
    from app.receipts import reading
    image = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(image, "PNG")
    monkeypatch.setattr(reading, "reader_from_env", lambda: None)  # the reading package is not installed
    reply = scan(client, image.getvalue())
    assert (reply.status_code, reply.json()["detail"]) == (503, "reader_off")


def test_a_photo_with_no_print_on_it_is_unreadable(client):
    image = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(image, "PNG")
    reply = scan(client, image.getvalue())
    assert (reply.status_code, reply.json()["detail"]) == (400, "receipt_unreadable")


def test_a_file_that_is_not_a_photo_is_refused(client):
    reply = scan(client, b"%PDF-1.4 not a photo")
    assert (reply.status_code, reply.json()["detail"]) == (400, "receipt_image_only")


def test_an_unknown_person_is_refused(client):
    reply = scan(client, person_id="p_zz")
    assert (reply.status_code, reply.json()["detail"]) == (404, "person_not_found")


def test_a_photo_is_sent_to_the_reader_once_and_then_answered_from_the_cache(client, tmp_path):
    from app.receipts import service
    image = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(image, "PNG")
    seen = []

    class Reader:
        def analyze(self, photo):
            seen.append(photo)
            return {"width": 300, "height": 400, "picked": None, "lines": [
                {"text": "KROGER", "box": [20, 20, 140, 40], "confidence": 0.9},
                {"text": "Whole Milk 1 gal  3.49", "box": [20, 80, 280, 100], "confidence": 0.9},
                {"text": "TOTAL  3.49", "box": [20, 120, 280, 140], "confidence": 0.9}]}

    first = service.scan(image.getvalue(), "p_c", reader=Reader())
    second = service.scan(image.getvalue(), "p_c", reader=Reader())
    assert len(seen) == 1 and first["total_cents"] == second["total_cents"] == 349
    assert "bill_date" in first["needs_check"]  # nothing read for the date: a person fills it


def test_a_new_reading_is_kept_outside_the_repo_and_the_seed_answers_stay_as_they_are(client, tmp_path):
    from app import db
    from app.receipts import service
    image = io.BytesIO()
    Image.new("RGB", (320, 420), "white").save(image, "PNG")
    seed_answers = sorted(p.name for p in db.draft_cache().iterdir())

    class Reader:
        def analyze(self, photo):
            return {"width": 320, "height": 420, "picked": None,
                    "lines": [{"text": "KROGER", "box": [20, 20, 140, 40], "confidence": 0.9}]}

    service.scan(image.getvalue(), "p_c", reader=Reader())
    assert sorted(p.name for p in db.draft_cache().iterdir()) == seed_answers  # nothing new next to the seed answers
    assert db.read_cache() == tmp_path / "reads" and len(list(db.read_cache().glob("*.json"))) == 1


def test_by_default_new_readings_go_to_the_git_ignored_data_folder(monkeypatch):
    from app import db
    monkeypatch.delenv("READ_CACHE", raising=False)
    assert db.read_cache() == db.ROOT / "data" / "drafts"
    assert "data/" in (db.ROOT / ".gitignore").read_text(encoding="utf-8").split()


@pytest.mark.parametrize("query,reason", [({"month": "2026-13"}, "invalid_month"), ({"category": "snacks"}, "invalid_category")])
def test_bad_list_filters_are_refused(client, query, reason):
    reply = client.get("/bills", params=query)
    assert (reply.status_code, reply.json()["detail"]) == (422, reason)


def test_the_page_and_categories_are_served(client):
    assert "<title>NDC Assist</title>" in client.get("/").text
    assert client.get("/receipts/categories").json()[0] == "groceries"
