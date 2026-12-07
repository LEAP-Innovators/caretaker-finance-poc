"""Unclear bills (receipts/service.py): a bill read with low confidence and saved unchanged is an anomaly until a person
checks it against the photo. And the flags table of a database made before unclear_bill exists is widened (db.py)."""
import io
import sqlite3

from PIL import Image

from app import db
from app.receipts import service

from .conftest import checked

URL = "/anomalies?person_id=p_c&month=2026-11"


class Reader:
    """A faded receipt: the shop is read well, the total and the date only with doubt."""

    def analyze(self, photo):
        return {"content": "", "pages": [], "documents": [{"fields": {
            "MerchantName": {"valueString": "Corner Market", "confidence": 0.97},
            "TransactionDate": {"valueDate": "2026-11-20", "confidence": 0.55},
            "Total": {"valueCurrency": {"amount": 18.40, "currencyCode": "USD"}, "confidence": 0.61},
            "Items": {"valueArray": [{"valueObject": {"Description": {"valueString": "Whole Milk 1 gal"},
                                                      "TotalPrice": {"valueCurrency": {"amount": 18.40}}}}]}}}]}


def faded_draft(colour="white"):
    image = io.BytesIO()
    Image.new("RGB", (300, 400), colour).save(image, "PNG")
    return service.scan(image.getvalue(), "p_c", reader=Reader())


def test_a_bill_read_with_doubt_and_saved_unchanged_is_an_unclear_bill(client):
    draft = faded_draft()
    assert {"bill_date", "total_cents"} <= set(draft["needs_check"])
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft)).json()
    [flag] = [f for f in saved["flags"] if f["kind"] == "unclear_bill"]
    assert flag["detail"] == ("The date and total were hard to read on this receipt. Check them against the photo, then "
                              "mark it as reviewed.")
    listed = client.get("/bills", params={"person_id": "p_c"}).json()
    assert [f["kind"] for row in listed if row["id"] == saved["id"] for f in row["open_flags"]] == ["unclear_bill"]


def test_a_value_the_person_corrected_raises_nothing(client):
    draft = faded_draft("gray")
    saved = client.post(f"/receipts/{draft['draft_id']}/save",
                        json=checked(draft, total_cents=1850, bill_date="2026-11-19")).json()
    assert [f for f in saved["flags"] if f["kind"] == "unclear_bill"] == []
    one = faded_draft("silver")
    saved = client.post(f"/receipts/{one['draft_id']}/save", json=checked(one, total_cents=1850)).json()
    [flag] = [f for f in saved["flags"] if f["kind"] == "unclear_bill"]
    assert flag["detail"].startswith("The date was hard to read")  # only what was left as read


def test_an_unclear_bill_is_an_anomaly_until_a_person_checks_it(client):
    before = {g["key"]: g for g in client.get(URL).json()["groups"]}
    draft = faded_draft()
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft)).json()
    after = {g["key"]: g for g in client.get(URL).json()["groups"]}
    assert after["anomaly"]["count"] == before["anomaly"]["count"] + 1
    review = client.get("/anomalies/review?person_id=p_c&month=2026-11").json()["summary"]["flags"]
    [item] = [i for i in review if i["bill_id"] == saved["id"]]
    assert item["what"] == "Unclear receipt, needs review"
    assert [(a["label"], a["do"]) for a in item["actions"]] == [("Mark as reviewed", "resolve"),
                                                                ("Open receipt", "open")]
    flag_id = item["actions"][0]["flag_id"]
    assert client.post(f"/reconcile/flags/{flag_id}/resolve", headers={"X-Caller": "o_1"}).status_code == 403
    assert client.post(f"/reconcile/flags/{flag_id}/resolve").status_code == 200
    settled = {g["key"]: g for g in client.get(URL).json()["groups"]}
    assert settled["anomaly"]["count"] == before["anomaly"]["count"]
    assert settled["saved"]["count"] == before["saved"]["count"] + 1
    with db.session() as conn:
        assert conn.execute("select reviewer from flag_reviews where flag_id = ?", (flag_id,)).fetchone()[
            "reviewer"] == "s_1"


def test_a_database_made_before_unclear_bill_gets_its_flags_widened(tmp_path, monkeypatch):
    file = tmp_path / "old.db"
    monkeypatch.setenv("DB_PATH", str(file))
    old = db.SCHEMA.read_text(encoding="utf-8").replace(", 'unclear_bill')", ")", 1)
    assert "'unclear_bill'" not in old.split("create table if not exists flags (")[1].split(");")[0]
    conn = sqlite3.connect(file)
    conn.executescript(old)
    conn.execute("insert into caretakers (id, name) values ('c_9', 'Test')")
    conn.execute("insert into people (id, name, caretaker_id, fund_type) values ('p_9', 'Test', 'c_9', 'family')")
    conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, status, created_at)
                    values ('b_9', 'p_9', 'c_9', 'Shop', '2026-11-01', 100, 'saved', 'now')""")
    conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                    values ('f_9', 'duplicate_bill', 'b_9', 'Kept.', 'closed', 'now')""")
    conn.execute("insert into flag_reviews values ('f_9', 's_1', 'now')")
    conn.commit()
    conn.close()
    db.init()
    db.init()  # twice is harmless
    with db.session() as conn:
        assert conn.execute("select kind, status, detail from flags where id = 'f_9'").fetchone() == {
            "kind": "duplicate_bill", "status": "closed", "detail": "Kept."}
        conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                        values ('f_10', 'unclear_bill', 'b_9', 'Check it.', 'open', 'now')""")
        assert {r["name"] for r in conn.execute("pragma index_list(flags)").fetchall()} >= {"flags_bill",
                                                                                             "flags_card_line"}
        assert conn.execute("pragma foreign_key_check").fetchall() == []
        assert conn.execute("select reviewer from flag_reviews where flag_id = 'f_9'").fetchone()["reviewer"] == "s_1"


class Faded:
    """A receipt so faded that the reader got it wrong while sure of itself (seen with the real reader, 7 Dec): the
    merchant garbled and the total ten times too big, both read with confidence; the date and the items not read."""

    def analyze(self, photo):
        return {"content": "", "pages": [], "documents": [{"fields": {
            "MerchantName": {"valueString": "TPS PHAREIAL Y", "confidence": 0.93},
            "Total": {"valueCurrency": {"amount": 116.00, "currencyCode": "USD"}, "confidence": 0.95}}}]}


def faded(colour):
    image = io.BytesIO()
    Image.new("RGB", (300, 400), colour).save(image, "PNG")
    return service.scan(image.getvalue(), "p_c", reader=Faded())


ITEM = {"description": "Vitamins", "quantity": "1", "total_cents": 11600, "category": "pharmacy"}


def test_a_receipt_partly_unreadable_is_unclear_even_where_the_reader_was_sure(client):
    draft = faded("ivory")
    assert draft["bill_date"] is None and draft["items"] == [] and "shop" not in draft["needs_check"]
    body = {"shop": draft["shop"], "bill_date": "2026-11-22", "total_cents": draft["total_cents"], "tax_cents": None,
            "items": [ITEM]}
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=body).json()
    [flag] = [f for f in saved["flags"] if f["kind"] == "unclear_bill"]
    assert flag["detail"] == ("Part of this receipt could not be read (the date and items). Check the merchant name and "
                              "total against the photo, then mark them as reviewed.")
    # The person corrected the merchant and the total themselves: they looked, so nothing is raised.
    again = faded("linen")
    fixed = client.post(f"/receipts/{again['draft_id']}/save", json={
        **body, "shop": "CVS Pharmacy", "total_cents": 1216, "items": [{**ITEM, "total_cents": 1216}]}).json()
    assert [f for f in fixed["flags"] if f["kind"] == "unclear_bill"] == []
    # Only the total kept as read: that is what is checked.
    third = faded("beige")
    kept = client.post(f"/receipts/{third['draft_id']}/save", json={**body, "shop": "CVS Pharmacy"}).json()
    [flag] = [f for f in kept["flags"] if f["kind"] == "unclear_bill"]
    assert flag["detail"].endswith("Check the total against the photo, then mark it as reviewed.")
