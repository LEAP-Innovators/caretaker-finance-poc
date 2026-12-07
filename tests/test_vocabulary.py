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
        for part in re.split(r"\$\{[^}]*\}", value):  # template text around each ${...}
            yield code.count("\n", 0, m.start()) + 1, part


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


def test_the_model_is_told_the_terms_and_agents_can_read_them(client):
    from app.summarizer.guards import RULES
    assert vocabulary.model_note() in RULES
    assert 'say "receipt", not "bill"' in RULES
    terms = {t["term"]: t for t in client.get("/vocabulary").json()}
    assert {"receipt", "transaction", "reconciliation", "exception", "missing receipt"} <= set(terms)
    assert "card payment" in terms["transaction"]["replaces"]
