"""What the chat does by itself, before any model: open a page, say what it can do, say how to do a task, or make a
report. NDC Assist is the first screen and its pages (Receipts, Reconciliation, Policies) open only from a link in an
answer, so on live "Open policy page?" was answered "I can't change anything from here", "can i see policies page"
and "hi" were turned away as off topic, and "How do I scan a receipt?" had no answer.

respond(question, name, month, may)   (answer, picture) for one of these requests, or None: the model answers it.
named(question)                       the page a question names, for a model reply that turned it away.
answer(page, month)                   the reply that opens a page.
links(pages, month)                   links to pages, for the picture beside an answer.

A picture's "go" is done as the answer arrives (a page opens, a report is made); a chat opened again later shows its
links only. A link's page may also be "scan" or "statement": the + menu's photo or statement picker.
"""
from __future__ import annotations

import re
from datetime import date

# page: (its name on screen, the permission that shows it)
PAGES = {"receipts": ("Receipts", "receipts:read"), "reconcile": ("Reconciliation", "reconcile:read"),
         "policies": ("Policies", "safe:read")}
ACTIONS = {"scan": ("Scan a receipt", "receipts:write"), "statement": ("Reconcile transactions (CSV)", "reconcile:write"),
           "home": ("Home", "summarizer:ask")}
# The words people use for each page. "Statement" alone is the family statement (a report), not a page.
NOUNS = {
    "policies": r"polic(?:y|ies)|safe|rules?|regulations?|guidelines?",
    "reconcile": r"reconcil\w*|exceptions?|(?:card|bank) statements?|transactions?|card payments?|matching",
    "receipts": r"receipts?|bills?",
}
PAGE_WORD = re.compile(r"\b(?:page|pages|tab|tabs|screen|section)\b", re.I)
GO = re.compile(r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open|go\s+to|goto|take\s+me\s+to|navigate\s+to|switch\s+to|"
                r"bring\s+up|jump\s+to|launch|visit|go\s+back\s+to)\b", re.I)
SEE = re.compile(r"\b(?:see|show|view|open|where)\b", re.I)
# Words a page request is made of besides the page itself. Anything else (a merchant, a topic, a resident) makes it a
# question for the model.
FILLER = set("""please can could would will you i we me us my our the a an to of for this that there now again back
open go goto take navigate switch bring up jump launch visit see show view display find get where is are how do
let want like page pages tab tabs screen section list all it them here link""".split())
MONTHS = set("""january february march april may june july august september october november december""".split())
WORD = re.compile(r"[a-z]+")
CHANGE_LINKS = ("receipts", "reconcile")

END = r"[\s!?.,]*$"
GREETING = re.compile(r"^(?:hi|hello|hey|hiya|good\s+(?:morning|afternoon|evening)|what\s+can\s+you\s+do|"
                      r"what\s+do\s+you\s+do|what\s+can\s+i\s+ask(?:\s+you)?|who\s+are\s+you|what\s+are\s+you|"
                      r"what\s+is\s+this(?:\s+app)?|how\s+does\s+this\s+(?:app\s+)?work|"
                      r"how\s+do\s+i\s+use\s+(?:this(?:\s+app)?|it|ndc\s+assist)|help(?:\s+me)?|i\s+need\s+help|"
                      r"get\s+started|start)(?:\s+(?:there|ndc\s+assist))?" + END, re.I)
THANKS = re.compile(r"^(?:thanks?|thank\s+you|thx|ok(?:ay)?\s+thanks?|great,?\s+thanks?|cheers)(?:\s+(?:so\s+much|a\s+lot))?" + END, re.I)
HOME = re.compile(r"^(?:please\s+)?(?:(?:go|take\s+me|bring\s+me|get\s+me)\s+)?(?:back\s+)?(?:to\s+)?(?:the\s+)?"
                  r"(?:home|start|main)(?:\s+(?:page|screen))?" + END + r"|^go\s+back" + END, re.I)
DOING = r"\b(?:how|where|can\s+i|want\s+to|need\s+to|let\s+me|help\s+me)\b"
SCAN = re.compile(r"\b(?:scan|upload|add|enter|record|take\s+a\s+(?:photo|picture)\s+of|photograph)\s+(?:a\s+|an\s+|the\s+|"
                  r"my\s+|new\s+|another\s+)*(?:receipts?|bills?)\b", re.I)
IMPORT = re.compile(r"\b(?:import|upload|add|load|bring\s+in)\s+(?:a\s+|an\s+|the\s+|my\s+|new\s+|this\s+month'?s\s+)*"
                    r"(?:card\s+|bank\s+)?(?:statements?|transactions|csv)\b", re.I)
ADD_POLICY = re.compile(r"\b(?:add|upload|put\s+in|load)\s+(?:a\s+|an\s+|the\s+|our\s+|new\s+|another\s+)*"
                        r"(?:company\s+)?polic(?:y|ies)\b", re.I)
FAMILY = re.compile(r"\b(?:family|expense|monthly|resident(?:'s)?(?:\s+expense)?)\s+statement\b|\bstatement\s+for\s+(?:the\s+)?"
                    r"family\b|\b(?:make|create|give\s+me|prepare)\s+(?:a|the)\s+report\b|\bprint\b.*\bstatement\b", re.I)
TREND = re.compile(r"^(?:please\s+)?(?:show|make|open|create|give\s+me)\b.*\b(?:trend|(?:six|6)\s+months?)\b", re.I)


def _pages_in(text: str) -> list[str]:
    return [page for page, nouns in NOUNS.items() if re.search(rf"\b(?:{nouns})\b", text, re.I)]


def named(question: str) -> str | None:
    """The one page the question names, when the rest of it is only words of asking: "can I see the policies?"."""
    text = (question or "").casefold()
    found = _pages_in(text)
    if len(found) != 1 or re.search(r"[0-9$]", text) or len(text.split()) > 12:
        return None
    nouns = re.compile(rf"\b(?:{NOUNS[found[0]]})\b", re.I)
    rest = [w for w in WORD.findall(nouns.sub(" ", text)) if w not in FILLER and w not in MONTHS]
    return found[0] if not rest else None


def asked(question: str) -> str | None:
    """The page a request asks to open: the page named and nothing else, and said as a request to open it (it starts
    with "open", "go to", "take me to" ..., or says "page", "tab" or "screen"). The policies are also opened for "can I
    see the policies?" or "policies" alone: a question about them always names its topic ("... on haircuts")."""
    page = named(question)
    text = (question or "").strip()
    if not page:
        return None
    if GO.search(text) or PAGE_WORD.search(text):
        return page
    return page if page == "policies" and (SEE.search(text) or len(text.split()) <= 2) else None


def links(pages, month: str | None = None) -> list[dict]:
    names = {**{p: f"Open {n}" for p, (n, _) in PAGES.items()}, **{p: n for p, (n, _) in ACTIONS.items()}}
    return [{"label": names[page], "page": page, "month": month or ""} for page in pages]


def answer(page: str, month: str | None = None) -> tuple[str, dict]:
    """The reply to a page request: what is shown, and the picture with its link and "go"."""
    name = PAGES[page][0]
    return f"Opening the {name} page.", {"title": f"{name} page", "links": links([page], month), "go": page}


def allowed(page: str, may) -> bool:
    return may((PAGES.get(page) or ACTIONS.get(page))[1])


def _month(month: str | None) -> str:
    try:
        return date.fromisoformat(f"{month}-01").strftime("%B %Y")
    except (TypeError, ValueError):
        return "this month"


def respond(question: str, name: str | None, month: str | None, may) -> tuple[str, dict | None] | None:
    """The chat's own reply to a greeting, a page request, a how-to, or a report, or None for the model.
    `name`: the resident picked on the page. `may`: the caller's permission check."""
    text = " ".join((question or "").split())
    if not text or len(text) > 160:
        return None
    whose = f"{name}'s" if name else "your residents'"
    shown = lambda pages: [p for p in pages if allowed(p, may)]
    if GREETING.match(text):
        return (f"Hi, I'm NDC Assist. Ask me about {whose} expenses, receipts, card transactions, exceptions and the "
                "company policies, in your own words. For example: \"What needs my attention?\", \"What were the "
                "grocery expenses this month?\" or \"Can the fund pay for gift cards?\". Tap + to scan a receipt, "
                "import a card statement or make a report. I can also open any page.",
                {"title": "Pages", "links": links(shown(["receipts", "reconcile", "policies"]), month)})
    if THANKS.match(text):
        return "You're welcome. Ask me anything else about " + whose + " money.", None
    if HOME.match(text):
        return "Back to the home screen.", {"title": "Home", "links": links(["home"]), "go": "home"}
    if TREND.search(text) and not re.search(r"\$|[0-9]{2,}", text) and may("receipts:read"):
        return (f"Showing {whose} expenses over the six months to {_month(month)}.",
                {"title": "Report", "links": [], "go": "report:trend"})
    if re.search(r"[0-9$]", text):
        return None
    doing = re.search(DOING, text, re.I) or len(text.split()) <= 5
    if doing and SCAN.search(text) and allowed("scan", may):
        return ("Tap + beside the question box and choose Scan a receipt photo, or tap the button below. Take a photo or pick "
                "one: I read the merchant, date, items and total, and you check them before saving. The receipt is then "
                "matched to its card transaction by itself.", {"title": "Receipts", "links": links(["scan"])})
    if doing and IMPORT.search(text) and allowed("statement", may):
        return ("Tap + beside the question box and choose Reconcile transactions (CSV), the card statement from the "
                "bank, or tap the button below. Each transaction is matched to its receipt, and anything to review shows up "
                "as an exception.", {"title": "Transactions", "links": links(["statement"])})
    if doing and ADD_POLICY.search(text) and allowed("policies", may):
        return ("Policies are added on the Policies page: choose a policy file (PDF, Markdown or text) and SAFE reads "
                "its sections and rules. After that every answer about it shows the section it comes from.",
                {"title": "Policies page", "links": links(["policies"], month)})
    if FAMILY.search(text) and may("receipts:read"):
        return (f"Making {whose} expense statement for {_month(month)}.",
                {"title": "Report", "links": [], "go": "report:family"})
    page = asked(question)
    if page and allowed(page, may):
        return answer(page, month)
    return None
