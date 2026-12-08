"""The controlled vocabulary (app/vocabulary.py) holds everywhere a person reads: every screen, chat answer, A2UI card,
agent tool description and workflow summary says "receipt", "transaction", "reconciled", "exception" and so on, never
the everyday words they replace. The scan reads the text people see (string literals and HTML text), not code names:
bills table, bill_id and /bills stay, they are the contract between the parts. A line marked "vocabulary-ok" (words
people type, another system's field names) is left out."""
import ast
import re
from pathlib import Path

from app import vocabulary

APP = Path(__file__).resolve().parent.parent / "app"
OLD = sorted({old for _term, (_means, olds) in vocabulary.TERMS.items() for old in olds}, key=len, reverse=True)
# A replaced word, alone or as a plural ("bills", "copies", "flags", "anomalies").
WORDS = re.compile(r"(?i)\b(" + "|".join(re.escape(o).replace(r"\ ", r"\s+") + r"(?:s|es)?" for o in OLD)
                   + r"|cop(?:y|ies)|anomal(?:y|ies))\b")
# Names and phrases that keep an everyday word on purpose.
KEEP = re.compile(r"(?i)Anomaly Detector|spend-down|(?:phone|water|gas|utility|electric) bills?|\bgroup_by\b.*")
# SQL, Cypher, regexes, URLs and CSS class lists are code, not words.
CODE = re.compile(r"(?is)\b(select|insert|update|delete|create|drop|alter)\b.*\b(from|into|set|table|where|rename)\b"
                  r"|\b(MATCH|MERGE|RETURN|UNWIND)\b|\(\?:|^/|[?&][a-z_]+="
                  r"|^\s*[a-z0-9]+(?:-[a-z0-9]+)+(?:\s+[a-z0-9-]+)*\s*$")
SKIP = {"vocabulary.py"}


def shown(text: str) -> bool:
    """Words a person reads: prose (two words or more) or a label (one capitalized word). Lower-case single words are
    keys, kinds and page names."""
    text = text.strip()
    return bool(text) and (bool(re.search(r"[A-Za-z]\s+[A-Za-z]", text)) or text[:1].isupper())


def bad(text: str) -> str | None:
    if not shown(text) or CODE.search(text):
        return None
    found = WORDS.search(KEEP.sub(" ", text))
    return found.group(0) if found else None


def _python(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
            and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.lineno, node.value


LITERAL = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'|`((?:[^`\\]|\\.)*)`', re.S)


def _js(path: Path):
    text = path.read_text(encoding="utf-8")
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))  # noqa: E731 - comments out, line numbers kept
    code = re.sub(r"/\*.*?\*/", blank, text, flags=re.S)
    code = re.sub(r"(?m)(^|[^:\\'\"])//[^\n]*", lambda m: m.group(1) + " " * (len(m.group(0)) - len(m.group(1))), code)
    for m in LITERAL.finditer(code):
        value = next(g for g in m.groups() if g is not None)
        line = code.count("\n", 0, m.start()) + 1
        parts = re.split(r"\$\{[^}]*\}", value)  # template text around each ${...}
        for part in parts:
            yield line, part
        # One word beside a ${...} is part of a sentence, not a key: `${shop} bill${total}` once named a chat. Read
        # again with a word standing in for each ${...}, unless the template is an address or a key ("bills/${id}").
        if m.group(3) is not None and len(parts) > 1 and not any(bad(p) for p in parts) and not re.search(r"[/_=#.:-]\$\{|\}[/_=#.-]|^[\w-]+\$\{", value):
            yield line, " Value ".join(parts)


def _html(path: Path):
    text = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m.group(0)), path.read_text(encoding="utf-8"), flags=re.S)
    text = re.sub(r"<(script|style)\b.*?</\1>", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)
    for m in re.finditer(r">([^<>]+)<|(?:aria-label|title|placeholder|alt)=\"([^\"]+)\"", text):
        yield text.count("\n", 0, m.start()) + 1, m.group(1) or m.group(2)


READERS = {".py": _python, ".js": _js, ".html": _html}


def findings(root: Path = APP) -> list[str]:
    out = []
    for path in sorted(root.rglob("*")):
        reader = READERS.get(path.suffix)
        if reader is None or path.name in SKIP or "__pycache__" in path.parts:
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for line, text in reader(path):
            if "vocabulary-ok" in lines[line - 1]:
                continue
            if word := bad(text):
                out.append(f"{path.relative_to(root)}:{line}: {word!r} in {text.strip()[:100]!r}")
    return out


def test_every_shown_word_is_from_the_controlled_vocabulary():
    assert findings() == []


def test_the_scan_catches_an_old_word_coming_back(tmp_path):
    (tmp_path / "page.js").write_text('const a = { label: "Save bill" };\nconst b = `Matched ${n} card payments`;\n'
                                      "// a comment about bills is fine\nconst key = \"bills\";\n", encoding="utf-8")
    (tmp_path / "view.html").write_text('<h1>Card statements</h1><button aria-label="Possible copy">x</button>'
                                        "<!-- bills in a comment are fine -->", encoding="utf-8")
    (tmp_path / "words.py").write_text('"""A docstring about bills is fine."""\nTILE = "Spent"\n'
                                       'SQL = "select * from bills where id = ?"\nFLAG = "Anomaly"\n'
                                       'KEPT = "Anomaly Detector"\n', encoding="utf-8")
    found = "\n".join(findings(tmp_path))
    for expected in ("page.js:1: 'bill'", "page.js:2: 'card payments'", "view.html:1: 'Card statements'",
                     "view.html:1: 'copy'", "words.py:2: 'Spent'", "words.py:4: 'Anomaly'"):
        assert expected in found, found
    assert "comment" not in found and "docstring" not in found and "select" not in found and "Detector" not in found
    assert len(found.splitlines()) == 6, found
    # One old word beside a ${...} is caught too (a chat was once named "CVS Pharmacy bill · $23.10"); an address is not.
    (tmp_path / "title.js").write_text('const t = `${shop || "A"} bill${total}`;\nconst u = `bills/${id}/photo`;\n'
                                       "const k = `bill-${id}`;\n", encoding="utf-8")
    assert [f for f in findings(tmp_path) if "title.js" in f] == [
        "title.js:1: 'bill' in 'Value  bill Value'"], findings(tmp_path)


def test_the_model_is_told_the_terms_and_agents_can_read_them(client):
    from app.summarizer.guards import RULES
    assert vocabulary.model_note() in RULES
    assert 'say "receipt", not "bill"' in RULES
    terms = {t["term"]: t for t in client.get("/vocabulary").json()}
    assert {"receipt", "transaction", "reconciliation", "exception", "missing receipt"} <= set(terms)
    assert "card payment" in terms["transaction"]["replaces"]


# Exception text kept before the vocabulary, as it was written, and what it says now.
KEPT = [
    ("The card paid $18.00 on Nov 12. It could be any of these bills: Great Clips Nov 10, Great Clips Nov 12. Pick the "
     "right one.",
     "The transaction of $18.00 on Nov 12 could be any of these receipts: Great Clips Nov 10, Great Clips Nov 12. Pick "
     "the right one."),
    ("The card paid $47.62 on Nov 21, but the Kroger bill that day says $45.62. Often tax or a tip. Check the bill.",
     "The transaction is $47.62 on Nov 21, but the Kroger receipt that day says $45.62. Often tax or a tip. Review the "
     "receipt."),
    ("The card paid $23.10 on Nov 20 and no bill matches it. Upload the bill if you have it.",
     "The transaction of $23.10 on Nov 20 has no receipt. Upload the receipt if you have it."),
    ("Several bills fit this payment. Pick the correct bill.",
     "Several receipts fit this transaction. Pick the correct receipt."),
    ("First bill from Millbrook Medical Supply, and it is $149.99 (Nov 18). Check it is right.",
     "First receipt from Millbrook Medical Supply, and it is $149.99 (Nov 18). Review it."),
    ("$149.99 at Kroger on Nov 18 is more than usual: the last 4 bills there were $5.49 to $47.62.",
     "$149.99 at Kroger on Nov 18 is more than usual: the last 4 receipts there were $5.49 to $47.62."),
    ("Looks like a copy of the Walmart bill from Nov 14: same shop, total and day. Check it before it is counted twice.",
     "Possible duplicate of the Walmart receipt from Nov 14: same merchant, total and day. Review it before it is "
     "counted twice."),
    ("Looks like a copy of the same shop bill from Nov 3: same shop and total. Check it before it is counted twice.",
     "Possible duplicate of the same merchant receipt from Nov 3: same merchant and total. Review it before it is "
     "counted twice."),
    ("The shop name, date and total were hard to read on this bill. Check them against the photo, then mark it checked.",
     "The merchant name, date and total were hard to read on this receipt. Check them against the photo, then mark it "
     "as reviewed."),
    ("The total was hard to read on this bill. Check it against the photo, then mark it checked.",
     "The total was hard to read on this receipt. Check it against the photo, then mark it as reviewed."),
]


def test_exception_text_kept_before_the_vocabulary_is_said_again_in_it():
    for old, new in KEPT:
        assert bad(old), old  # the scan would catch the old sentence
        assert vocabulary.reword(old) == new
        assert vocabulary.reword(new) == new and bad(new) is None  # already right: left alone
    assert vocabulary.reword("Kept.") == "Kept." and vocabulary.reword("") == ""


def test_a_database_with_old_exception_text_is_reworded_once_at_start_and_every_exception_reads_right(client):
    from app import db
    from .test_anomalies import statement
    statement(client)  # raises November's exceptions
    with db.session() as conn:
        seeded = conn.execute("select id, detail from flags").fetchall()
        assert len(seeded) >= 4 and [f["detail"] for f in seeded if bad(f["detail"])] == []  # as written today
        for index, (old, _new) in enumerate(KEPT):
            conn.execute("update flags set detail = ? where id = ?", (old, seeded[index % len(seeded)]["id"]))
        changed = {seeded[index % len(seeded)]["id"]: new for index, (_old, new) in enumerate(KEPT)}
    db.init()
    db.init()  # again: nothing more changes
    with db.session() as conn:
        after = {f["id"]: f["detail"] for f in conn.execute("select id, detail from flags").fetchall()}
    assert {key: after[key] for key in changed} == changed
    assert {f["id"]: f["detail"] for f in seeded if f["id"] not in changed} == {
        key: text for key, text in after.items() if key not in changed}
    review = client.get("/anomalies/review?person_id=p_a&month=2026-11").json()
    assert [i["detail"] for i in review["summary"]["flags"] if bad(i["detail"])] == []


def test_numbers_covered_with_the_old_word_are_shown_with_dots_after_a_restart(client):
    from app import db
    from app.reconcile import statements
    from .test_anomalies import statement
    statement(client)
    with db.session() as conn:
        line = conn.execute("select id from card_lines order by id limit 1").fetchone()
        old = "SHELL OIL ACCT [covered]"  # as an older version stored a covered number
        conn.execute("update card_lines set description = ? where id = ?", (old, line["id"]))
        conn.execute("update flags set detail = ? where id = (select min(id) from flags)", (f"The transaction {old}",))
    db.init()
    with db.session() as conn:
        assert conn.execute("select description from card_lines where id = ?", (line["id"],)).fetchone()["description"] == \
            f"SHELL OIL ACCT {statements.COVER}"
        assert conn.execute("select count(*) as n from flags where detail like '%[covered]%'").fetchone()["n"] == 0
