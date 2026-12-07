"""SAFE: policy documents in one place, read into rules and a graph, asked with cited answers; company policy first."""
import io
import json

import pytest

from app import access, db, llm
from app.safe import kgraph, reading, rules, service

from .conftest import CLEARED


@pytest.fixture(autouse=True)
def no_model_from_the_machine(monkeypatch):
    """The rule tests take no database fixture, so they clear the machine's model settings themselves: an earlier
    live test can leave the real model on in this process, and then the model, not the word reader, finds the rules."""
    for name in CLEARED:
        monkeypatch.delenv(name, raising=False)


CFR = "42-cfr-483-10-resident-funds.md"
HOUSE_RULES = (b"# Petty cash\n\nWe may keep up to $200 in petty cash for each resident.\n\n"
               b"# Haircuts\n\nHaircuts can be paid from the resident's personal funds.\n\n"
               b"# Snacks\n\nSnacks must not be bought with a resident's funds.\n")


def text_pdf(pages: list[list[str]]) -> bytes:
    """A small PDF with real text on each page (Helvetica), as a scanner with text recognition makes."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        body = "BT /F1 11 Tf 15 TL 72 740 Td " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
        objects.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {len(objects)} 0 R >>")
        kids.append(len(objects))
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("latin-1"))
    return out.getvalue()


def upload(client, data, name="house-rules.md", caller="s_1", scope="user", title=""):
    """SAFE is an internal admin tool: the admin (s_1) adds policies; staff only ask them."""
    return client.post("/safe/documents", files={"file": (name, data, "text/markdown")},
                       data={"scope": scope, "title": title}, headers={"X-Caller": caller})


# Reading ---------------------------------------------------------------------------------------------------------------

def test_a_markdown_policy_keeps_its_own_numbering_as_the_place_a_citation_points_at():
    sections = reading.read((service.SEED / CFR).read_bytes(), "text/markdown", "CFR")
    refs = [s["ref"] for s in sections]
    assert refs[:4] == ["(f)(10)", "(f)(10)(i)", "(f)(10)(ii)(A)", "(f)(10)(ii)(B)"]
    medicaid = sections[3]
    assert medicaid["title"] == "Deposit of funds: residents whose care is funded by Medicaid"
    assert "in excess of $50" in medicaid["text"]


def test_plain_text_is_split_at_numbered_headings_and_a_pdf_page_by_page():
    text = b"Purpose\n1. Petty cash\nKeep no more than $40 in petty cash.\n2. Receipts\nKeep every receipt."
    split = reading.read(text, "text/plain", "Rules")
    assert [(s["ref"], s["title"]) for s in split] == [("Rules", "Rules"), ("1.", "Petty cash"), ("2.", "Receipts")]
    pdf = text_pdf([["1. Gifts", "Gifts must not cost more than $25."], ["2. Clothing", "Clothing may be bought."]])
    sections = reading.read(pdf, "application/pdf", "Handbook")
    assert [(s["page"], s["title"]) for s in sections] == [(1, "Gifts"), (2, "Clothing")]
    assert sections[0]["ref"] == "page 1, 1."


@pytest.mark.parametrize("data, kind, said", [
    (b"", "text/plain", "empty"),
    (b"\xff\xfe\x00junk", "text/plain", "UTF-8"),
    (b"%PDF-1.4 not really", "application/pdf", "could not be opened"),
])
def test_a_file_safe_cannot_read_says_why_in_plain_words(data, kind, said):
    with pytest.raises(reading.Unreadable, match=said):
        reading.read(data, kind, "x")


def test_only_pdf_markdown_and_text_files_are_taken():
    assert reading.media_type("Rules.PDF") == "application/pdf"
    assert reading.media_type("rules.md", "application/octet-stream") == "text/markdown"
    with pytest.raises(reading.Unreadable):
        reading.media_type("rules.docx", "application/pdf")  # the name decides, not the browser's claim


# Rules and clashes ------------------------------------------------------------------------------------------------------

def test_a_dollar_cap_is_a_limit_even_when_the_sentence_says_not():
    assert rules.kind_of("The facility must maintain personal funds that do not exceed $50 in petty cash.") == "limit"
    assert rules.kind_of("You may not use the $30 per month personal needs funds to buy items.") == "not_allowed"
    assert rules.kind_of("Gifts purchased on behalf of a resident may be charged.") == "allowed"
    assert rules.amount_cents("in excess of $1,250.50") == 125050


def test_a_list_takes_the_kind_of_its_lead_and_keeps_it_in_front():
    found, _ = rules.find({"ref": "x", "title": "x", "text":
                           "Being a payee does not give you authority to:\n\n- Lend the beneficiary's funds to anyone."})
    assert found and found[0]["kind"] == "not_allowed"
    assert found[0]["statement"].startswith("Being a payee does not give you authority to: Lend")
    assert found[0]["topic"] == "loans and debts"


def test_a_user_rule_clashes_only_when_it_allows_more_than_company_policy():
    company = [{"id": "k1", "topic": "grooming and hygiene", "kind": "not_allowed", "statement": "no", "amount_cents": None},
               {"id": "k2", "topic": "cash and withdrawals", "kind": "limit", "statement": "$50", "amount_cents": 5000}]

    def user(kind, topic, cents=None):
        return {"topic": topic, "kind": kind, "statement": "mine", "amount_cents": cents}

    assert rules.clash(user("allowed", "grooming and hygiene"), company)[0]["id"] == "k1"
    assert rules.clash(user("limit", "cash and withdrawals", 20000), company)[0]["id"] == "k2"
    assert rules.clash(user("limit", "cash and withdrawals", 3000), company) is None   # stricter: no clash
    assert rules.clash(user("not_allowed", "grooming and hygiene"), company) is None   # stricter: no clash
    assert rules.clash(user("allowed", "general"), company) is None
    duty = [{"id": "k3", "topic": "food and meals", "kind": "must", "amount_cents": None,
             "statement": "When preparing foods and meals, a facility must take into consideration residents' needs."}]
    snacks = {"topic": "food and meals", "kind": "not_allowed", "amount_cents": None,
              "statement": "Snacks must not be bought with a resident's funds."}
    meals = {**snacks, "statement": "Meals must not be prepared for residents."}
    assert rules.clash(snacks, duty) is None  # one topic, two different things: no clash
    assert rules.clash(meals, duty)[0]["id"] == "k3"


def test_the_model_picks_rules_but_only_its_word_for_word_sentences_are_kept(monkeypatch):
    section = {"ref": "(a)", "title": "Petty cash", "text": "Keep no more than $40 in petty cash. Count it weekly."}
    reply = {"rules": [{"sentence": "Keep no more than $40 in petty cash.", "kind": "limit", "topic": "cash and withdrawals"},
                       {"sentence": "Keep no more than $400 in petty cash.", "kind": "limit", "topic": "cash and withdrawals"},
                       {"sentence": "Count it weekly.", "kind": "invented", "topic": "general"}],
             "terms": ["petty cash", "a term not in the text"]}
    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": json.dumps(reply)})
    found, terms = rules.find(section)
    assert {(r["statement"], r["amount_cents"]) for r in found} == {("Keep no more than $40 in petty cash.", 4000)}
    assert terms == ["petty cash"]


def test_without_the_model_the_words_still_find_the_rules(monkeypatch):
    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: (_ for _ in ()).throw(llm.ModelOff()))
    found, _ = rules.find({"ref": "(a)", "title": "x", "text": "Keep no more than $40 in petty cash."})
    assert found[0]["kind"] == "limit" and found[0]["amount_cents"] == 4000


# The service through the API -------------------------------------------------------------------------------------------

def test_safe_starts_with_the_real_company_policies_read_in(policies, client):
    docs = client.get("/safe/documents", headers={"X-Caller": "c_1"}).json()
    company = [d for d in docs["documents"] if d["scope"] == "company"]
    assert docs["may"] == {"upload_own": False, "upload_company": False}  # staff ask the policies, they add none
    assert {d["short"] for d in company} == {"42 CFR 483.10", "SSA payee guide"}
    assert all(d["status"] == "ready" and d["sections"] > 10 and d["rules"] > 20 for d in company)
    assert all(d["source"].startswith(("https://www.ecfr.gov/", "https://www.ssa.gov/")) for d in company)


def test_no_made_up_fund_rules_are_left():
    root = service.ROOT
    assert not (root / "seed" / "fund_rules.pdf").exists()
    assert not (root / "seed" / "fund_rules.index.json").exists()
    manifest = json.loads((service.SEED / "policies.json").read_text(encoding="utf-8"))
    assert all(d["source"].startswith("https://") for d in manifest["documents"])


@pytest.mark.parametrize("question, cite, words", [
    ("How much can be kept in petty cash for a Medicaid resident?", "42 CFR 483.10 (f)(10)(ii)(B)", "$50"),
    ("Can we charge a resident for a haircut?", "42 CFR 483.10 (f)(11)(i)", "hair"),
    ("How long must receipts be kept?", "SSA payee guide, Developing an Accounting System", "2 calendar years"),
    ("Can we buy a gift for a resident from their funds?", "42 CFR 483.10 (f)(11)(ii)", "Gifts purchased"),
])
def test_an_answer_quotes_the_rule_and_cites_its_section(policies, client, question, cite, words):
    body = client.post("/safe/ask", json={"question": question}, headers={"X-Caller": "c_1"}).json()
    assert body["sources"][0]["cite"] == cite
    assert words in body["answer"] and "[1]" in body["answer"]
    assert body["by"] == "words"


def test_a_question_no_policy_covers_says_so(policies, client):
    body = client.post("/safe/ask", json={"question": "What is the capital of France?"}).json()
    assert body["answer"].startswith("The policies do not say") and body["sources"] == []


def test_an_own_policy_that_allows_more_is_flagged_and_the_company_policy_applies(policies, client):
    added = upload(client, HOUSE_RULES, title="House rules").json()
    assert added["status"] == "ready" and added["scope"] == "user" and added["conflicts"] == 2
    clashes = client.get("/safe/conflicts", headers={"X-Caller": "s_1"}).json()["conflicts"]
    assert {(c["user_statement"], c["company_document"]) for c in clashes} == {
        ("We may keep up to $200 in petty cash for each resident.", "42 CFR 483.10"),
        ("Haircuts can be paid from the resident's personal funds.", "42 CFR 483.10")}
    assert not any("Snacks" in c["user_statement"] for c in clashes)  # stricter than company policy: no clash
    body = client.post("/safe/ask", json={"question": "How much petty cash can we keep?"},
                       headers={"X-Caller": "s_1"}).json()
    assert body["sources"][0]["scope"] == "company"  # company policy first
    assert "the company policy applies" in body["answer"]


def test_an_own_policy_is_seen_and_used_only_by_its_owner(policies, client):
    added = upload(client, HOUSE_RULES).json()
    other = client.get("/safe/documents", headers={"X-Caller": "c_2"}).json()["documents"]
    assert added["id"] not in {d["id"] for d in other}
    assert client.get(f"/safe/documents/{added['id']}", headers={"X-Caller": "c_2"}).status_code == 404
    assert client.get("/safe/conflicts", headers={"X-Caller": "c_2"}).json()["conflicts"] == []
    found = client.get("/safe/search", params={"q": "petty cash"}, headers={"X-Caller": "c_2"}).json()
    assert all(s["scope"] == "company" for s in found["sources"])
    assert client.delete(f"/safe/documents/{added['id']}", headers={"X-Caller": "c_2"}).status_code == 403


def test_only_who_has_safe_access_adds_policies_staff_and_fund_officers_ask_them(client):
    for caller in ("c_1", "o_1"):
        for scope in ("company", "user"):
            assert upload(client, b"# Rule\n\nGifts may be bought.", caller=caller, scope=scope).status_code == 403
    added = upload(client, b"# Rule\n\nGifts may be bought.", caller="s_1", scope="company")
    assert added.status_code == 200 and added.json()["scope"] == "company"
    seen = client.get("/safe/documents", headers={"X-Caller": "c_3"}).json()["documents"]
    assert added.json()["id"] in {d["id"] for d in seen}


def test_the_same_file_twice_is_kept_once_and_a_wrong_file_is_refused(client):
    first = upload(client, HOUSE_RULES).json()
    again = upload(client, HOUSE_RULES).json()
    assert again["again"] is True and again["id"] == first["id"]
    refused = client.post("/safe/documents", files={"file": ("rules.docx", b"PK", "application/pdf")},
                          headers={"X-Caller": "s_1"})
    assert refused.status_code == 415 and "PDF, Markdown" in refused.json()["detail"]["message"]


def test_a_pdf_that_cannot_be_read_is_marked_and_says_why(client):
    failed = client.post("/safe/documents", files={"file": ("scan.pdf", b"%PDF-1.4 no text", "application/pdf")},
                         headers={"X-Caller": "s_1"}).json()
    assert failed["status"] == "failed" and "could not be opened" in failed["failure"]


def test_removing_an_own_policy_takes_its_file_and_clashes_with_it(policies, client, fresh):
    added = upload(client, HOUSE_RULES).json()
    with db.session() as conn:
        key = conn.execute("select storage_key from safe_documents where id = ?", (added["id"],)).fetchone()
    assert (fresh / "safe" / key["storage_key"]).exists()
    kept = client.get(f"/safe/documents/{added['id']}/file")
    assert kept.content == HOUSE_RULES and kept.headers["x-content-type-options"] == "nosniff"
    assert client.delete(f"/safe/documents/{added['id']}").status_code == 200
    assert not (fresh / "safe" / key["storage_key"]).exists()
    assert client.get("/safe/conflicts").json()["conflicts"] == []


def test_a_model_answer_without_a_cite_or_with_a_figure_no_policy_states_is_not_shown(policies, client, monkeypatch):
    monkeypatch.setattr(llm, "on", lambda: True)
    for invented in ("You may keep $75 in petty cash. [1]", "You may keep $50 in petty cash."):
        monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": invented})
        body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
        assert body["by"] == "words" and "$75" not in body["answer"]
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": "No more than $50 for a Medicaid resident. [1]"})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["by"] == "model" and body["sources"][0]["cite"] == "42 CFR 483.10 (f)(10)(ii)(B)"
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": "No more than $50 for a Medicaid resident [1][B]."})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["answer"] == "No more than $50 for a Medicaid resident [1]."  # a list letter is no citation
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": "No more than $50 for a Medicaid resident [1][11]."})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["answer"] == "No more than $50 for a Medicaid resident [1]."  # "(f)(11)" read as a source: dropped
    monkeypatch.setattr(llm, "chat", lambda *a, **k: {"content": "No more than $50 [1]. Gifts are fine [11]."})
    body = client.post("/safe/ask", json={"question": "How much petty cash for a Medicaid resident?"}).json()
    assert body["by"] == "words"  # a claim that cites only a source that is not there: not shown


def test_the_policies_look_up_fits_in_what_the_model_is_shown(policies, client):
    from app.summarizer import lookups

    upload(client, HOUSE_RULES * 30)
    result = lookups.policies(access.caller("s_1"), "petty cash haircuts receipts records gifts")
    assert len(json.dumps(result, ensure_ascii=False)) < 6000


# The graph -------------------------------------------------------------------------------------------------------------

def test_the_graph_links_a_found_section_to_others_on_the_same_topic(with_graph, policies, client):
    with db.session() as conn:
        medicaid = conn.execute("select id from safe_sections where ref = '(f)(10)(ii)(B)'").fetchone()["id"]
        counts = {label: conn.execute(f"""select count(*) as n from ag_catalog.cypher('{kgraph.name()}',
                  $$MATCH (n:{label}) RETURN n$$) as (n ag_catalog.agtype)""").fetchone()["n"]
                  for label in ("Document", "Section", "Rule", "Topic", "Term")}
    assert counts["Document"] == 2 and counts["Section"] > 20 and counts["Rule"] > 50 and counts["Topic"] > 5
    linked = kgraph.related([medicaid], "c_1")
    assert linked and medicaid not in linked
    assert any("deposits and accounts" in links for links in linked.values())
    found = service.search(access.caller("c_1"), "petty cash for Medicaid residents")
    assert any(s["found"] == "linked" and s["links"] for s in found["sources"])


def test_an_own_policy_in_the_graph_is_linked_only_for_its_owner(with_graph, policies, client):
    added = upload(client, HOUSE_RULES).json()
    with db.session() as conn:
        mine = conn.execute("select id from safe_sections where document_id = ?", (added["id"],)).fetchall()
        medicaid = conn.execute("select id from safe_sections where ref = '(f)(10)(ii)(B)'").fetchone()["id"]
    own = {s["id"] for s in mine}
    assert own & set(kgraph.related([medicaid], "s_1"))
    assert not own & set(kgraph.related([medicaid], "c_2"))
    client.delete(f"/safe/documents/{added['id']}")
    assert not own & set(kgraph.related([medicaid], "s_1"))


# Permissions -----------------------------------------------------------------------------------------------------------

def test_safe_declares_its_permissions_and_the_roles_grant_them():
    assert {"safe:read", "safe:write", "safe:manage"} <= set(access.permissions())
    roles = access.roles()["roles"]
    assert {"safe:read", "safe:write", "safe:manage"} <= set(roles["admin"]["permissions"])
    assert [p for p in roles["caretaker"]["permissions"] if p.startswith("safe:")] == ["safe:read"]
    assert roles["fund_officer"]["permissions"].count("safe:read") == 1
    assert "safe:write" not in roles["fund_officer"]["permissions"]


def test_no_stray_control_bytes_in_the_code_or_the_policies():
    """A shell edit once turned a regex's \\b into a backspace byte, silently (no error, a wrong match)."""
    root = service.ROOT
    files = [f for folder in ("app", "tests", "evals", "scripts", "seed/policies") for f in (root / folder).rglob("*")
             if f.suffix in (".py", ".js", ".css", ".html", ".json", ".md", ".sql") and f.is_file()]
    bad = [str(f.relative_to(root)) for f in files
           if any(c in f.read_bytes() for c in (b"\x08", b"\r", b"\x0c", b"\x07"))]
    assert files and bad == []


# SAFE's own MCP ------------------------------------------------------------------------------------------------------

def test_safe_has_its_own_mcp_with_the_same_permissions(policies, fresh):
    import time

    from .test_mcp import call, refusal, running_app

    with running_app() as url:
        safe_url = url.replace("/mcp/", "/safe/mcp/")
        for _ in range(100):  # the seed's policies are read in just after the app starts
            if all(d["status"] == "ready" for d in service.documents(access.caller("s_1"))):
                break
            time.sleep(0.1)
        assert sorted(call(safe_url, "c_1", None)) == ["add_policy", "ask_policy", "list_conflicts",
                                                        "list_policies", "search_policies"]
        answered = call(safe_url, "c_1", "ask_policy", question="How much petty cash for a Medicaid resident?")
        assert answered.structured_content["sources"][0]["cite"] == "42 CFR 483.10 (f)(10)(ii)(B)"
        refused = call(safe_url, "c_1", "add_policy", file_name="rules.md", text="# R\n\nGifts may be bought.")
        assert refusal(refused) == "not_allowed"
        added = call(safe_url, "s_1", "add_policy", file_name="rules.md", text="# R\n\nGifts may be bought.",
                     scope="company")
        assert added.structured_content["status"] == "ready" and added.structured_content["scope"] == "company"
        assert refusal(call(safe_url, None, "list_policies")) == "caller_needed"
