"""One test (or more) per finding of the 8 Dec review that was fixed: each failed before its fix.

Kept together so the review's findings can be traced to their guards; each test names the finding it covers."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
from pathlib import Path

import pytest
from PIL import Image

from app import db
from tests.conftest import checked, scan

ROOT = Path(__file__).resolve().parents[1]


def blank_photo(text_colour: int = 0) -> bytes:
    """A photo no cache knows (its hash is new each colour)."""
    buffer = io.BytesIO()
    Image.new("RGB", (400, 200), (255, 255 - text_colour, 255)).save(buffer, "JPEG")
    return buffer.getvalue()


class FakeReader:
    """Answers like the reader, with one line that holds a full card number."""

    def __init__(self):
        self.calls = 0

    def analyze(self, image: bytes) -> dict:
        self.calls += 1
        return {"reader": "fake", "width": 400, "height": 200, "picked": None, "lines": [
            {"text": "CORNER SHOP", "box": [10, 10, 200, 30], "score": 0.99},
            {"text": "VISA 4111 1111 1111 1111", "box": [10, 50, 300, 70], "score": 0.99},
            {"text": "TOTAL 5.00", "box": [10, 90, 200, 110], "score": 0.99}]}


# Security and privacy ------------------------------------------------------------------------------------------------

def test_a_kept_chat_about_a_resident_closes_when_the_resident_moves_to_another_caretaker(client):
    """Recheck resident access when reopening chats."""
    c_1 = {"X-Caller": "c_1"}
    kept = client.post("/chats/note", headers=c_1, json={
        "kind": "family", "person_id": "p_a", "month": "2026-11", "question": "Family statement",
        "answer": "Agnes spent money."}).json()
    assert client.get(f"/chats/{kept['conversation_id']}", headers=c_1).status_code == 200
    with db.session() as conn:
        conn.execute("update people set caretaker_id = 'c_2' where id = 'p_a'")
    assert client.get(f"/chats/{kept['conversation_id']}", headers=c_1).status_code == 404
    assert client.get("/chats", params={"person_id": "p_a"}, headers=c_1).status_code == 403


def test_a_general_chat_holds_back_an_answer_about_a_resident_who_moved(client):
    """Recheck resident access when reopening chats (a chat about no one resident)."""
    with db.session() as conn:
        bill = conn.execute("select id from bills where person_id = 'p_a' limit 1").fetchone()["id"]
        conn.execute("""insert into conversations (id, caller_id, person_id, title, created_at, updated_at)
                        values ('cv_t', 'c_1', null, 'Spending', '2026-12-01', '2026-12-01')""")
        conn.execute("""insert into chats (id, conversation_id, question, answer, bill_ids, figures, steps, tools_used,
                        visual, created_at) values ('ch_t', 'cv_t', 'What did Agnes buy?', 'Agnes bought milk.', ?,
                        '[]', '[]', '[]', '', '2026-12-01')""", (json.dumps([bill]),))
        conn.execute("update people set caretaker_id = 'c_2' where id = 'p_a'")
    from app.summarizer.service import HELD_BACK
    opened = client.get("/chats/cv_t", headers={"X-Caller": "c_1"}).json()
    assert opened["messages"][0]["answer"] == HELD_BACK and opened["messages"][0]["bills"] == []
    listed = client.get("/chats", headers={"X-Caller": "c_1"}).json()
    assert [row["last"] for row in listed if row["conversation_id"] == "cv_t"] == [HELD_BACK]


def test_a_read_kept_on_disk_has_no_card_number_and_the_photo_is_still_blacked_out(fresh, monkeypatch):
    """Remove sensitive data from temporary receipt storage (the reader's answer)."""
    from app.receipts import reading, service
    photo, reader = blank_photo(), FakeReader()
    _, result = service.read_photo(photo, reader)
    kept = (fresh / "reads" / f"{hashlib.sha256(photo).hexdigest()}.json").read_text(encoding="utf-8")
    assert "4111" not in kept and "[redacted]" in kept
    again = json.loads(kept)
    assert reading.private_image(reading.normalized_image(photo), again)  # the marked line is still blacked out
    with Image.open(io.BytesIO(reading.private_image(reading.normalized_image(photo), again))) as picture:
        assert picture.getpixel((100, 60))[0] < 40  # inside the card number's box: black


def test_the_photo_as_sent_is_deleted_once_its_draft_is_made(client, fresh):
    """Remove sensitive data from temporary receipt storage (the upload)."""
    from app.receipts import service
    from tests.conftest import DEMO_PHOTO
    key = service.keep_upload(DEMO_PHOTO.read_bytes())
    other = service.keep_upload(DEMO_PHOTO.read_bytes())
    assert key != other  # one upload per scan: two scans of one photo never delete each other's
    service.read_upload(key)
    service.scan_upload(key, "p_a", "d_review")
    assert not (fresh / "photos" / "uploads" / key).exists()
    assert (fresh / "photos" / "uploads" / other).exists()


def test_a_damaged_read_on_disk_is_read_again(fresh):
    """Recover from a damaged receipt OCR cache."""
    from app.receipts import service
    photo, reader = blank_photo(1), FakeReader()
    (fresh / "reads").mkdir(parents=True, exist_ok=True)
    (fresh / "reads" / f"{hashlib.sha256(photo).hexdigest()}.json").write_text('{"lines": [', encoding="utf-8")
    _, result = service.read_photo(photo, reader)
    assert reader.calls == 1 and result["lines"][0]["text"] == "CORNER SHOP"
    service.read_photo(photo, reader)
    assert reader.calls == 1  # read once more, then answered from the repaired file


def test_an_upload_bigger_than_its_path_allows_is_refused_before_it_is_read(client):
    """Enforce upload limits before multipart parsing."""
    from app.receipts import reading
    big = b"\xff\xd8" + b"0" * (reading.MAX_IMAGE_BYTES + 100_000)
    reply = client.post("/receipts/scan", data={"person_id": "p_a"}, files={"photo": ("bill.jpg", big, "image/jpeg")})
    assert reply.status_code == 413 and reply.json()["detail"] == "upload_too_large"
    said = client.post("/safe/documents", content=b"x", headers={"content-length": str(50_000_000),
                                                                 "content-type": "multipart/form-data; boundary=x"})
    assert said.status_code == 413


def test_the_image_trusts_forwarded_addresses_only_from_private_proxies():
    """Limit which proxies can set the login rate-limit identity."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    start = (ROOT / "scripts" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "--forwarded-allow-ips" not in dockerfile + start  # the start script sets no list of its own
    assert "ENV FORWARDED_ALLOW_IPS=127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16" in dockerfile
    from uvicorn.middleware.proxy_headers import _TrustedHosts
    trusted = _TrustedHosts("127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16")
    assert trusted.get_trusted_client_host("1.2.3.4, 8.8.8.8, 172.18.0.5") == "8.8.8.8"  # a made-up first address


def test_the_pdf_reader_is_past_both_memory_advisories():
    """Update the PDF parser to an unaffected release (GHSA-5chg-c4f3-fw2p < 7.1.1, GHSA-vxwm-8m4v-3m2w < 7.2.0)."""
    import pypdf
    assert tuple(int(n) for n in pypdf.__version__.split(".")[:2]) >= (7, 2)
    assert "pypdf==7.3.1" in (ROOT / "requirements.txt").read_text(encoding="utf-8")


def test_a_username_with_letters_outside_ascii_is_a_wrong_sign_in_not_an_error(monkeypatch):
    """Handle Unicode usernames during login."""
    import bcrypt
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.login import install
    monkeypatch.setenv("DEMO_SESSION_SECRET", "test-session-secret")
    monkeypatch.setenv("DEMO_PASSWORD_HASH", bcrypt.hashpw(b"example", bcrypt.gensalt()).decode())
    app = FastAPI()
    install(app)
    reply = TestClient(app, base_url="https://test").post("/login", json={"username": "José", "password": "example"})
    assert reply.status_code == 401


# Financial accuracy --------------------------------------------------------------------------------------------------

def test_one_receipt_of_the_same_amount_from_another_merchant_is_confirmed_not_matched():
    """Check merchant agreement before auto-matching."""
    from app.reconcile import matching
    line = {"id": "l1", "line_date": "2026-11-05", "description": "AMAZON MKTP US*2K4", "amount_cents": -1200}
    walmart = {"id": "b1", "shop": "Walmart", "bill_date": "2026-11-04", "total_cents": 1200}
    decision = matching.decide(line, [walmart])
    assert decision.outcome == "choose_match" and decision.bills == [walmart]
    assert "merchant on the statement is different" in matching.detail(decision)
    same = {**line, "description": "WAL-MART #5521"}
    assert matching.decide(same, [walmart]).outcome == "match"
    assert matching.same_shop("CVS/PHARMACY #08812", "CVS") and matching.same_shop("SQ *ACE HDWE 5678", "Ace Hardware")
    assert matching.same_shop("BROOKSIDE CLINIC", "Brookside Clinic") and matching.same_shop("", "Walmart")
    assert not matching.same_shop("SHELL OIL 57442", "Kroger")


def test_items_and_tax_that_do_not_come_to_the_total_raise_an_exception_to_check(client):
    """Validate receipt totals against tax and item amounts."""
    draft = scan(client).json()
    body = checked(draft)
    body["items"][0]["total_cents"] += 500
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=body).json()
    assert [f["kind"] for f in saved["flags"]] == ["unclear_bill"] and "add up to" in saved["flags"][0]["detail"]
    fine = scan(client, person_id="p_d").json()
    assert client.post(f"/receipts/{fine['draft_id']}/save", json=checked(fine)).json()["flags"] == []


def test_a_receipt_that_may_not_be_in_dollars_is_saved_only_once_confirmed(client):
    """Require confirmation when receipt currency is uncertain."""
    draft = scan(client).json()
    with db.session() as conn:
        conn.execute("update drafts set body = ? where id = ?",
                     (json.dumps({**draft, "needs_check": draft["needs_check"] + ["currency"]}), draft["draft_id"]))
    refused = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft))
    assert refused.status_code == 422 and refused.json()["detail"] == "currency_unconfirmed"
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft, currency_confirmed=True))
    assert saved.status_code == 200
    page = (ROOT / "app" / "web" / "receipts.js").read_text(encoding="utf-8")
    chat = (ROOT / "app" / "web" / "chat.js").read_text(encoding="utf-8")
    assert "currency_confirmed: true" in page and "currency_confirmed: true" in chat


def test_statement_amounts_are_checked_as_printed_before_they_are_cleaned():
    """Validate statement amounts before normalizing them."""
    from app.reconcile import statements
    for printed in ("12,34", "1,2,3", "1234,567", "--5", "$5$"):
        with pytest.raises(statements.Refused) as refused:
            statements.read(f"date,description,amount\n2026-11-03,X,\"{printed}\"\n", "2026-11")
        assert refused.value.reason == "invalid_statement_amount", printed
    lines = statements.read('date,description,amount\n2026-11-03,X,"$-1,234.56"\n2026-11-04,Y,-$7\n', "2026-11")
    assert [line["amount_cents"] for line in lines] == [-123456, -700]


def test_the_month_review_counts_money_out_only_like_the_statement_report(client):
    """Use the same reconciliation denominator in both reports."""
    from app.reconcile import steps
    with db.session() as conn:
        before, _ = steps.month_review(conn, "p_a", "2026-11")
        statement = conn.execute("select id from statements where person_id = 'p_a' limit 1").fetchone()
        if statement is None:
            conn.execute("insert into statements values ('st_t', 'p_a', '2026-11', 'x.csv', '2026-12-01')")
        sid = statement["id"] if statement else "st_t"
        conn.execute("insert into card_lines values ('cl_refund', ?, 'p_a', '2026-11-20', 'REFUND', 1500)", (sid,))
        after, _ = steps.month_review(conn, "p_a", "2026-11")
    assert after["lines"] == before["lines"]


def test_a_transaction_too_many_receipts_fit_stays_open_after_a_new_receipt(client):
    """Keep ambiguous transactions visible for review."""
    from app.reconcile import rematch
    with db.session() as conn:
        conn.execute("insert into statements values ('st_amb', 'p_a', '2026-11', 'x.csv', '2026-12-01')")
        conn.execute("insert into card_lines values ('cl_amb', 'st_amb', 'p_a', '2026-11-21', 'KROGER #0417', -777)")
        conn.execute("""insert into flags (id, kind, card_line_id, detail, status, created_at)
                        values ('f_amb', 'missing_receipt', 'cl_amb', 'No receipt', 'open', '2026-12-01')""")
        for n in range(4):
            conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents,
                            photo_path, status, duplicate_of, created_at)
                            values (?, 'p_a', 'c_1', 'Kroger', '2026-11-20', 777, null, null, 'saved', null, ?)""",
                         (f"b_amb{n}", f"2026-12-01T00:00:0{n}"))
    rematch.bill_saved("b_amb3")
    with db.session() as conn:
        assert conn.execute("select status from flags where id = 'f_amb'").fetchone()["status"] == "open"


def test_a_statement_and_a_trend_count_tax_and_charges_as_their_own_part(client):
    """Show incomplete category totals as incomplete: the parts add up to the month."""
    def cents(text):
        return round(float(text.replace("$", "").replace(",", "")) * 100)
    body = client.get("/reports/family-statement", params={"person_id": "p_a", "month": "2026-11"}).json()
    rows = body["summary"]["bars"]["rows"]
    assert sum(cents(r["value"]) for r in rows) == cents(body["summary"]["tiles"][0]["value"])
    assert "Tax and other charges" in [r["name"] for r in rows]


def test_a_month_outside_this_century_is_refused_not_an_error(client):
    """Reject invalid report months with a validation error."""
    for month in ("0000-01", "0001-01"):
        assert client.get("/reports/trend", params={"person_id": "p_a", "month": month}).status_code == 422
        assert client.get("/reports/family-statement", params={"person_id": "p_a", "month": month}).status_code == 422


# Reliability and workflows -------------------------------------------------------------------------------------------

def test_after_save_work_stays_open_while_the_graph_is_behind(client, monkeypatch):
    """Keep failed receipt follow-up work eligible for retry."""
    from app.flows import service as flows

    async def behind(bill_id, person_id):
        return {"matched": [], "flags": [], "graph": "behind"}

    monkeypatch.setattr(flows, "_run_bill_saved", behind)
    draft = scan(client).json()
    bill = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft)).json()
    asyncio.run(flows.bill_saved(bill["id"], "p_a"))
    with db.session() as conn:
        row = conn.execute("select done_at, last_error from pending_work where bill_id = ?", (bill["id"],)).fetchone()
    assert row["done_at"] is None and row["last_error"] == "graph_behind"


def test_a_receipt_with_no_item_rows_gets_one_row_for_the_whole_receipt_and_saves(client, monkeypatch):
    """Let caretakers save receipts with no printed item rows."""
    from app.receipts import reading
    real = reading.draft_fields

    def no_items(*args, **kwargs):
        read = real(*args, **kwargs)
        return {**read, "fields": {**read["fields"], "items": []}}

    monkeypatch.setattr(reading, "draft_fields", no_items)
    draft = scan(client).json()
    assert [i["description"] for i in draft["items"]] == ["Whole receipt"] and draft["whole_receipt"]
    saved = client.post(f"/receipts/{draft['draft_id']}/save", json=checked(draft))
    assert saved.status_code == 200, saved.text
    with db.session() as conn:
        item = conn.execute("select total_cents from bill_items where bill_id = ?", (saved.json()["id"],)).fetchone()
    assert item["total_cents"] == draft["total_cents"] - (draft["tax_cents"] or 0)


def test_the_receipts_page_keeps_a_save_message_on_the_resident_it_was_saved_for():
    """Keep save confirmations on the originating resident's screen."""
    page = (ROOT / "app" / "web" / "receipts.js").read_text(encoding="utf-8")
    assert "const who = person(), whoName = personName();" in page and "if (who !== person()) {" in page


def test_a_long_policy_paragraph_is_kept_whole_across_parts():
    """Preserve long paragraphs when indexing policies."""
    from app.safe import reading
    words = [f"word{n}." if n % 40 == 39 else f"word{n}" for n in range(4000)]
    parts = reading._split_long({"ref": "4.2", "title": "Long", "text": " ".join(words)})
    assert len(parts) > 1 and all(len(p["text"]) <= reading.MAX_SECTION_CHARS for p in parts)
    assert " ".join(p["text"] for p in parts).split() == words


def test_a_policy_whose_reading_was_cut_off_is_read_when_uploaded_again(client):
    """Allow interrupted policy uploads to resume."""
    from tests.test_safe import HOUSE_RULES, upload
    first = upload(client, HOUSE_RULES).json()
    with db.session() as conn:
        conn.execute("delete from safe_sections where document_id = ?", (first["id"],))
        conn.execute("update safe_documents set status = 'reading', ready_at = null where id = ?", (first["id"],))
    again = upload(client, HOUSE_RULES).json()
    assert again["again"] and again["status"] == "ready" and again["sections"] > 0


def test_every_sentence_of_a_policy_answer_must_cite_a_source(policies, client, monkeypatch):
    """Check citations for every policy claim."""
    from app import llm
    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "No more than $50 for a Medicaid resident [1]. Gifts can always be bought with the fund too."})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["by"] == "words"
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "No more than $50 for a Medicaid resident [1]. The rest is kept in an account [1]."})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["by"] == "model"
    # Answers the real model wrote (8 Dec), true to the policy, that a stricter check turned down: a line resting on
    # the section's title ("... funded by Medicaid"), and a closing line after the last mark.
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "For a Medicaid resident, the facility must maintain personal funds that do not exceed $50 in a "
                   "non-interest bearing account, interest-bearing account, or petty cash fund. This means up to $50 can "
                   "be kept in petty cash for a Medicaid resident. Funds over $50 must be deposited in an "
                   "interest-bearing account separate from the facility's operating accounts. [1]"})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["by"] == "model"
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "Yes, the facility must purchase a surety bond or provide other assurance satisfactory to the "
                   "Secretary to assure the security of all personal funds of residents deposited with the facility "
                   "[1]. This is a requirement under 42 CFR 483.10 (f)(10)(vi)."})
    body = client.post("/safe/ask", json={"question": "Does the facility need a surety bond for resident funds?"}).json()
    assert body["by"] == "model"
    # A made-up line after the last mark is still turned down.
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "Yes, the facility must purchase a surety bond [1]. Bonds are always paid for by the families."})
    body = client.post("/safe/ask", json={"question": "Does the facility need a surety bond for resident funds?"}).json()
    assert body["by"] == "words"


def test_a_true_opening_line_in_another_form_of_the_policys_word_is_shown(policies, client, monkeypatch):
    """Live, 8 Dec: "Can resident money be mixed with the facility's own money?" got one quoted line, not the model's
    answer. Its opening line ("... cannot be mixed ...") was turned down because the policies say "mix" and
    "commingling"; and the section that forbids commingling was not among the sources."""
    from app import access, llm
    from app.safe import service
    question = "Can resident money be mixed with the facility's own money?"
    found = {service.cite(s): s["n"] for s in service.search(access.caller("c_1"), question, meaning=False)["sources"]}
    assert {"42 CFR 483.10 (f)(10)(iii)", "SSA payee guide, Collective Accounts"} <= set(found), found
    marks = f"[{found['42 CFR 483.10 (f)(10)(iii)']}][{found['SSA payee guide, Collective Accounts']}]"
    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": "Resident money cannot be mixed with the facility's own money. The facility's system must preclude "
                   f"any commingling of resident funds with facility funds {marks}."})
    body = client.post("/safe/ask", json={"question": question}, headers={"X-Caller": "c_1"}).json()
    assert body["by"] == "model"
    assert {s["cite"] for s in body["sources"]} == {"42 CFR 483.10 (f)(10)(iii)", "SSA payee guide, Collective Accounts"}
    # An opening line the sources do not hold is still turned down.
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {
        "content": f"Families always decide where the money goes. The system must preclude any commingling {marks}."})
    assert client.post("/safe/ask", json={"question": question}, headers={"X-Caller": "c_1"}).json()["by"] == "words"


def test_a_starting_policy_that_was_removed_stays_removed_when_the_app_starts_again(policies, client):
    """Preserve deletion of bundled policies across restart."""
    from app.safe import service
    documents = client.get("/safe/documents").json()["documents"]
    seeded = next(d for d in documents if d["uploaded_by"] == service.SEED_OWNER)
    assert client.delete(f"/safe/documents/{seeded['id']}").status_code == 200
    assert service.load_seed() == []
    titles = [d["title"] for d in client.get("/safe/documents").json()["documents"]]
    assert seeded["title"] not in titles


def test_a_policy_file_named_in_any_language_opens(client):
    """Support Unicode names when opening policy originals."""
    from tests.test_safe import HOUSE_RULES
    added = client.post("/safe/documents", files={"file": ("Política de caja 规则.md", HOUSE_RULES, "text/markdown")},
                        data={"title": ""}).json()
    opened = client.get(f"/safe/documents/{added['id']}/file")
    assert opened.status_code == 200 and opened.content == HOUSE_RULES
    assert "filename*=UTF-8''Pol%C3%ADtica" in opened.headers["content-disposition"]


def test_a_note_with_a_field_that_is_not_text_is_refused_cleanly(client):
    """Reject non-string chat note fields cleanly."""
    base = {"kind": "family", "person_id": "p_a", "month": "2026-11", "question": "Family statement"}
    for bad in ({"answer": {"a": 1}}, {"title": ["x"]}, {"chat_id": 5}, {"show": ["all"]}, {"kind": ["family"]}):
        reply = client.post("/chats/note", json={**base, **bad})
        assert reply.status_code == 422, bad
