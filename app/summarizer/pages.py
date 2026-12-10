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

from .. import vocabulary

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
                      r"(?:can|could)\s+you\s+help(?:\s+me)?(?:\s+please)?|i\s+need\s+(?:some\s+)?help|get\s+started|start)(?:\s+(?:there|ndc\s+assist))?" + END, re.I)
# Small talk, read word by word so a typo or a stretched word still counts: "Hii there", "heyyy", "Good morninggg!",
# "thank u so much", "ok cool", "bye for now". Letters said twice or more count once ("hii" is "hi", "hello" is "helo"),
# so every word list below is squeezed the same way. A message with any other word (a merchant, a month, a question)
# is not small talk and goes on as before: "Hi, how much did Agnes spend at Walmart?" is a question.
SQUEEZE = re.compile(r"([a-z])\1+")
_squeezed = lambda words: {SQUEEZE.sub(r"\1", w) for w in words.split()}  # noqa: E731
HELLO = _squeezed("hi hello helo hellow hallo hey heya heyo hiya hai hy hie howdy yo hola namaste greetings morning "
                  "afternoon evening gm welcome")
FRIENDLY = _squeezed("there all everyone everybody team folks guys ndc assist assistant bot friend dear buddy again good "
                     "and oh well so ok okay")
_phrases = lambda src: re.compile("^(?:" + SQUEEZE.sub(r"\1", src) + ")$")  # noqa: E731
HOW_ARE = _phrases(r"how are you(?: doing| today)?|how r u|how are u|how r you|hows it going|how is it going|"
                   r"how are things|how do you do|whats up|wassup|sup|how have you been|hows your day|how is your day|"
                   r"hows you")
MEET = _phrases(r"nice to meet you|pleased to meet you|good to meet you")
WHO = _phrases(r"whats your name|what is your name|are you (?:a |an )?(?:bot|robot|ai|human|real person|person)|"
               r"are you real|is this (?:a )?(?:bot|robot|ai|human|real person|person)")
THANK = _squeezed("thanks thank thanku thankyou thx ty tq cheers appreciate appreciated")
THANKS_TOO = _squeezed("you u so much a lot very many ok okay great perfect awesome nice cool brilliant lovely that thats "
                       "was it helps helped helpful really for the help again all good got")
BYE = _squeezed("bye byebye goodbye cya later night farewell ttyl")
BYE_TOO = _squeezed("good see you u then for now ok okay thanks thank thats all it for today done im i am finished have "
                    "a nice great day take care no that is nothing else")
BYE_SAID = {SQUEEZE.sub(r"\1", s) for s in ("thats all", "that is all", "thats all for now", "thats all for today",
                                             "im done", "i am done", "all done", "nothing else", "no thanks",
                                             "no thank you", "im finished", "i am finished")}
OKAY = _squeezed("ok okay k alright sure cool great nice good fine noted understood got it perfect awesome right "
                 "i see makes sense lol haha hmm wow oh great")


def _words(text: str) -> list[str]:
    """Lower case, letters only, each letter said twice or more said once: "Hiii there!!" -> ["hi", "there"]."""
    text = text.casefold().replace("’", "").replace("'", "")
    return [SQUEEZE.sub(r"\1", w) for w in re.findall(r"[a-z]+", text)]


def small_talk(text: str, name: str | None = None) -> str | None:
    """"hello", "how are you", "thanks", "bye" or "ok", or None when the message is anything else. The resident's own
    name may be in it ("Hi Agnes"). A message with no letters or digits at all (an emoji, "?") counts as hello."""
    if not re.search(r"[0-9a-z]", text, re.I):
        return "hello"
    words = _words(text)
    friendly = FRIENDLY | _squeezed((name or "").casefold())
    if len(words) > 10:
        return None
    rest = [w for w in words if w not in HELLO and w not in friendly]
    for kind, phrase in (("how are you", HOW_ARE), ("meet", MEET), ("who", WHO)):
        if phrase.match(" ".join(rest)) or phrase.match(" ".join(words)):
            return kind
    if words and not rest and any(w in HELLO for w in words):
        return "hello"
    # "Hey there, what can you do?": a hello in front of a question about the chat itself.
    raw = re.findall(r"[a-z]+", text.casefold().replace("’", "").replace("'", ""))
    lead = next((n for n, w in enumerate(raw) if SQUEEZE.sub(r"\1", w) not in HELLO | friendly), len(raw))
    if 0 < lead < len(raw) and any(SQUEEZE.sub(r"\1", w) in HELLO for w in raw[:lead]) \
            and GREETING.match(" ".join(raw[lead:])):
        return "hello"
    said = " ".join(words)
    if FILLER_SAID.match(said):
        return "filler"
    if any(w in THANK for w in words) and all(w in THANK or w in THANKS_TOO or w in friendly for w in words) \
            and not any(w in BYE for w in words):
        return "thanks"
    if (any(w in BYE for w in words) or said in BYE_SAID or said.endswith(tuple(BYE_SAID))) \
            and all(w in BYE or w in BYE_TOO or w in friendly for w in words):
        return "bye"
    if words and all(w in OKAY for w in words):
        return "ok"
    return None


# On 9 Dec a run of everyday messages on the local chat found more of the same: "sorry", "never mind", "what's an
# exception", "who made this?", "is my data safe?", "new chat", "print" and "explain that" were all turned away as off
# topic or answered "I can't change anything from here". Each below has a fixed reply, checked against what the app
# does; anything that needs the records still goes to the model.
FILLER_SAID = _phrases(r"sorry|so sorry|oops|my bad|no worries|no problem|never mind|nevermind|nvm|wait|hold on|"
                       r"one sec|one second|one moment|just a moment|hmm|hm|umm|um|uh|let me think|ok wait")
# A word about the previous answer. With an earlier answer in the chat the model answers it (guards.RULES rule 0);
# as the first message there is nothing to explain yet.
FOLLOW_UP = re.compile(r"^(?:explain(?:\s+(?:that|this|it|more))?(?:\s+please)?|(?:i\s+)?(?:don'?t|do\s+not)\s+"
                       r"(?:understand|get\s+it)|what\s+does\s+(?:that|this|it)\s+mean|what\s+do\s+you\s+mean|"
                       r"why(?:\s+(?:is\s+that|so))?|how\s+come|how\s+so|and(?:\s+then)?|go\s+on|continue|"
                       r"(?:tell\s+me\s+)?more(?:\s+(?:detail|details|info))?(?:\s+please)?|(?:in\s+)?more\s+detail"
                       r"(?:\s+please)?|elaborate|say\s+more|(?:can\s+you\s+)?(?:repeat|say)\s+(?:that|it)(?:\s+again)?|"
                       r"repeat|again|simpler|in\s+simpler\s+words|huh|what|pardon|come\s+again|really|are\s+you\s+sure)"
                       + END, re.I)
MORE = re.compile(r"^(?:anything|what)\s+else|^show\s+me(?:\s+(?:more|again|that))?" + END, re.I)


def for_model(question: str, earlier: bool) -> str:
    """The question as the model is given it. A follow-up about the previous answer ("why?", "I don't understand",
    "go on") is said in full: on 9 Dec the model, given only "why?", turned it away as off topic, and the answers after
    that refusal drifted into policy quotes. Anything else is passed as it is."""
    text = " ".join((question or "").replace("’", "'").split())
    if earlier and (FOLLOW_UP.match(text) or MORE.match(text)):
        return (f"The person replied \"{text}\" to your previous answer. Answer about the same thing as that answer: "
                "call the same look-up again, then explain it in simpler words or with more detail.")
    return question


INTRO = re.compile(r"^(?:(hi+|hel+o+|hey+|hiya|good\s+(?:morning|afternoon|evening))[\s,!.]+)?(i\s*'?\s*a?m|"
                   r"this\s+is|my\s+name\s+is)\s+([a-z][a-z'-]{1,20})(?:\s+[a-z][a-z'-]{1,20})?"
                   r"(?:\s+(?:from|at|with)\s+[a-z0-9 &'.-]{1,40})?" + END, re.I)
NOT_A_NAME = set("""done finished back here ok okay good fine well great sorry new looking trying not confused lost
just still sure ready happy glad afraid going asking checking wondering busy tired the a an in on me him her it
working new here""".split())
LANGUAGE = re.compile(r"\b(?:speak|talk|answer|reply|write)\b.*\b(?:spanish|french|german|hindi|chinese|portuguese|"
                      r"tagalog|vietnamese|korean|arabic|russian|another\s+language|other\s+languages?)\b|"
                      r"^(?:en\s+)?espa(?:ñ|n)ol\b|\bhabla", re.I)
WHEN = re.compile(r"^what(?:'?s|\s+is)?\s+(?:the\s+)?(?:time|date|day|today'?s\s+date|month|year)(?:\s+(?:is\s+it|"
                  r"today|now|it\s+is))?" + END + r"|^what\s+(?:time|day|month|year)\s+is\s+it" + END, re.I)
# What a word on the screens means, from the controlled vocabulary (app/vocabulary.py), so the chat says it the same
# way as every screen. "What does reconciled mean?", "what's an exception", "define spending variance".
# "What are the exceptions?" and "what is the balance?" ask for the records, so "the" is only taken with "mean" or
# "define": "what does the balance mean?".
ASKS_MEANING = (r"^(?:(?:what\s+(?:is|are)|what'?s)\s+(?:an?\s+)?\"?(?:WORD)\"?|what\s+does\s+(?:the\s+word\s+|the\s+|"
                r"an?\s+)?\"?(?:WORD)\"?\s+mean|(?:define|meaning\s+of|what\s+do\s+you\s+mean\s+by)\s+(?:the\s+word\s+|"
                r"the\s+|an?\s+)?\"?(?:WORD)\"?)(?:\s+here)?" + END)
EXTRA_MEANINGS = {
    "multiple possible receipts": "Two or three receipts could fit the same transaction. A person picks the right one: "
                                  "the chat never guesses.",
    "SAFE": "the company policy library. Admins add policies on the Policies page, and a question about what the "
            "policies allow is answered with the exact section it comes from. When the policies do not cover a "
            "question, the answer says so.",
    "MCP": "Model Context Protocol, the open standard AI assistants use to work with other systems. Through it an AI "
           "agent can scan a receipt photo into a draft, list receipts and exceptions, and ask questions like this "
           "chat, with the same permissions as the person it works for. Only a person can save a receipt.",
}
WORDS = {  # the words people use -> the term they mean
    r"reconciled|reconcile": "reconciled", r"reconciliation|reconciling": "reconciliation",
    r"exceptions?|anomal(?:y|ies)": "exception", r"missing\s+receipts?": "missing receipt",
    r"unclear\s+receipts?": "unclear receipt", r"(?:possible\s+)?duplicates?": "possible duplicate",
    r"amount\s+mismatch(?:es)?|mismatch(?:es)?": "amount mismatch", r"unusual\s+amounts?": "unusual amount",
    r"(?:spending\s+)?variances?": "spending variance", r"merchants?": "merchant",
    r"expense\s+categor(?:y|ies)|categor(?:y|ies)": "expense category",
    r"(?:funds?\s+)?balance": "balance", r"(?:the\s+)?anomaly\s+detector": "anomaly detector",
    r"(?:resident\s+)?expense\s+statement": "resident expense statement",
    r"multiple\s+possible\s+receipts?": "multiple possible receipts", r"safe": "SAFE", r"mcp": "MCP",
}
MEANING = [(re.compile(ASKS_MEANING.replace("WORD", words), re.I), term) for words, term in WORDS.items()]
MEANING_LINKS = {"reconciled": ["reconcile"], "reconciliation": ["reconcile"], "exception": ["reconcile"],
                 "missing receipt": ["scan"], "unclear receipt": ["receipts"], "possible duplicate": ["receipts"],
                 "amount mismatch": ["reconcile"], "unusual amount": ["reconcile"], "spending variance": ["reconcile"],
                 "multiple possible receipts": ["reconcile"], "anomaly detector": ["reconcile"], "SAFE": ["policies"]}


def meaning(text: str) -> tuple[str, str] | None:
    """(term, what it means) when the message only asks what a word on the screens means, else None."""
    for pattern, term in MEANING:
        if pattern.match(text):
            said = EXTRA_MEANINGS.get(term) or vocabulary.TERMS[term][0]
            return term, said
    return None


# Questions about NDC Assist itself, each with one fixed answer that says only what is true of the app.
ABOUT = [
    (re.compile(r"\b(?:who\s+(?:made|built|created|developed|owns)\s+(?:this|you|it|ndc\s+assist)|are\s+you\s+"
                r"(?:chat\s*gpt|gpt|openai|copilot|gemini|claude)|which\s+(?:ai|model|llm)|what\s+(?:ai|model|llm)\s+"
                r"(?:is\s+this|are\s+you|do\s+you\s+use)|is\s+this\s+(?:chat\s*gpt|gpt))\b", re.I),
     "I'm NDC Assist, a proof of concept for the Business Office. An AI model (GPT-4.1 mini on Azure OpenAI) reads your "
     "question and chooses which records to look up. Every figure comes from those records, never from the model's own "
     "maths, and each answer lists the receipts behind it.", []),
    (re.compile(r"\b(?:is\s+(?:my|our|the|this)\s+(?:data|information|info)\s+(?:safe|secure|private)|(?:data|privacy)\s+"
                r"(?:safe|secure|protected)|who\s+can\s+see\s+(?:this|my|our|the)\s+(?:data|information|records)|"
                r"is\s+this\s+(?:safe|secure|private)|privacy)\b", re.I),
     "Your records stay in NDC Assist's own database. Each person sees only the residents they look after, card and "
     "account numbers are hidden, and nothing is changed from the chat. To answer a question, the question and the "
     "records it needs are sent to Azure OpenAI, which does not use them to train its models.", []),
    (re.compile(r"\bwhere\s+(?:does|do|did)\s+(?:the|this|your|my)\s+(?:data|information|numbers|records|figures)\s+"
                r"come\s+from\b|\bwhat\s+(?:data|records)\s+do\s+you\s+(?:use|have|read)\b", re.I),
     "From three places: receipts from photos people scan (tap +, then Scan a receipt photo), transactions from the "
     "bank's CSV (tap +, then Reconcile transactions) and policies an admin adds on the Policies page. I only read "
     "them; nothing is changed from the chat.", ["receipts", "reconcile", "policies"]),
    (re.compile(r"\b(?:how\s+accurate|are\s+you\s+(?:accurate|right|reliable)|can\s+i\s+trust|how\s+reliable|do\s+you\s+"
                r"make\s+mistakes|are\s+(?:the\s+)?(?:numbers|figures|answers)\s+(?:right|correct|accurate))\b", re.I),
     "Every figure I give comes from a look-up of the records, never from the AI's own maths, and each answer lists the "
     "receipts behind it so you can check. A scanned receipt is a draft until a person checks and saves it.", []),
    (re.compile(r"\b(?:why\s+is\s+(?:the\s+|that\s+|this\s+)?(?:bar|line|it)\s+(?:orange|green|red|yellow)|what\s+do\s+"
                r"(?:the\s+)?colou?rs\s+mean|(?:orange|green)\s+(?:bar|part)\s+mean)\b", re.I),
     "On the home card, green is transactions reconciled with a receipt and orange is exceptions waiting for a person "
     "to review. Ask \"What needs my attention?\" to see the exceptions.", ["reconcile"]),
]
# What a person asks the chat to do that is done elsewhere in the app: where it is, in the app's own words.
ACTIONS_ASKED = [
    (re.compile(r"^(?:please\s+)?(?:start\s+(?:over|again|a\s+new\s+(?:chat|conversation))|new\s+(?:chat|conversation)|"
                r"clear\s+(?:the\s+|this\s+)?(?:chat|conversation|screen)|reset(?:\s+(?:the\s+|this\s+)?chat)?|"
                r"open\s+a\s+new\s+chat)" + END, re.I),
     "Tap New chat at the top to start a new chat. This one stays in your chats.", []),
    (re.compile(r"^(?:please\s+|can\s+you\s+|how\s+(?:do|can)\s+i\s+)?(?:delete|remove|erase)\s+(?:this|the|my|a)\s+"
                r"(?:chat|conversation)s?" + END, re.I),
     "Open your chats with the menu button at the top left, then tap the bin beside this chat. A deleted chat can't be "
     "brought back; the receipts and transactions it showed stay.", []),
    (re.compile(r"^(?:please\s+)?undo(?:\s+(?:that|this|it))?" + END, re.I),
     "Nothing in the chat changes the records, so there is nothing to undo. Changes are made on the Receipts and "
     "Reconciliation pages.", ["receipts", "reconcile"]),
    (re.compile(r"\b(?:e-?mail|send|share|text|whatsapp)\b.*\b(?:family|daughter|son|relative|this|it|statement|"
                r"report|receipts?)\b", re.I),
     "I can't send messages. Tap +, choose Resident expense statement, then Print or save as PDF, and send the PDF.",
     []),
    (re.compile(r"\b(?:excel|spreadsheet|csv\s+file|export)\b", re.I),
     "I can't export to Excel yet. Tap +, choose Resident expense statement, then Print or save as PDF.", []),
]
PRINT = re.compile(r"^(?:please\s+)?(?:print|download|save\s+as\s+(?:a\s+)?pdf|make\s+(?:a\s+)?pdf|pdf)(?:\s+(?:it|this|"
                   r"that|the\s+receipts|her\s+receipts|the\s+report|a\s+report|this\s+month))?" + END, re.I)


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


def respond(question: str, name: str | None, month: str | None, may,
            earlier: bool = False, last: str | None = None) -> tuple[str, dict | None] | None:
    """The chat's own reply to a greeting, a page request, a how-to, or a report, or None for the model.
    `name`: the resident picked on the page. `may`: the caller's permission check. `earlier`: the chat already has an
    answer, so "why?" or "explain that" is about it and goes to the model. `last`: that answer, so "why?" after a
    refusal is answered with the reason, not with the records."""
    text = " ".join((question or "").replace("’", "'").split())
    if not text or len(text) > 160:
        return None
    whose = f"{name}'s" if name else "your residents'"
    shown = lambda pages: [p for p in pages if allowed(p, may)]
    ask = f"Ask me about {whose} expenses, receipts, transactions or the policies, for example \"What needs my attention?\""
    chat = small_talk(text, name)
    if chat == "thanks":
        return f"You're welcome. Ask me anything else about {whose} money.", None
    if chat == "bye":
        return "Goodbye. This chat stays here for when you come back.", None
    if chat == "ok":
        return f"Ask me anything about {whose} expenses, receipts, transactions or the policies whenever you're ready.", None
    if chat == "filler":
        return f"No problem. {ask} whenever you're ready.", None
    if chat == "how are you":  # often mid-chat, after the hello: no second introduction
        return (f"I'm well, thanks for asking. What would you like to know about {whose} expenses, receipts or the "
                "policies?", None)
    if (FOLLOW_UP.match(text) or MORE.match(text)) and last:
        if last.startswith(("I can only help with", "I'm built only for")):
            return (f"I'm built only for {whose} expenses, receipts, transactions, exceptions and the company "
                    "policies, so I stay on those. Try asking \"What needs my attention?\"", None)
        if last.startswith(("I can only answer about", "Each chat is about the resident")):
            return ("Each chat is about the resident picked at the top of the page, so it reads only their records. To "
                    "ask about someone else, pick them there.", None)
        if last.startswith(("I can't change anything", "The chat only reads the records")):
            return ("The chat only reads the records. Changes are made on the Receipts and Reconciliation pages, where "
                    "a person checks them before they count.",
                    {"title": "Pages", "links": links(shown(CHANGE_LINKS), month)})
    if FOLLOW_UP.match(text):
        return None if earlier else (f"There's nothing to explain yet. {ask}.", None)
    intro = INTRO.match(text)
    if intro and (intro[1] or not intro[2].casefold().startswith("i")) and intro[3].casefold() not in NOT_A_NAME:
        chat, met = "meet", intro[3].capitalize()
    else:
        met = None
    if LANGUAGE.search(text):
        return f"I answer in English for now. {ask}.", None
    if WHEN.match(text):
        return f"I can't tell the time, but the page is showing {_month(month)}. {ask}.", None
    found = meaning(text)
    if found:
        term, said = found
        named = {"SAFE": "SAFE is", "MCP": "MCP is"}.get(term, f"\"{term[0].upper()}{term[1:]}\" means")
        said = said if term in ("SAFE", "MCP", "multiple possible receipts") else said[0].lower() + said[1:]
        if term == "multiple possible receipts":
            named, said = "\"Multiple possible receipts\" means", said[0].lower() + said[1:]
        more = " Ask \"What needs my attention?\" to see the open ones." if term == "exception" else ""
        pages = shown(MEANING_LINKS.get(term, []))
        return f"{named} {said}{more}", ({"title": "Pages", "links": links(pages, month)} if pages else None)
    for pattern, said, pages in ABOUT + ACTIONS_ASKED:
        if pattern.search(text):
            pages = shown(pages)
            return said, ({"title": "Pages", "links": links(pages, month)} if pages else None)
    if PRINT.match(text) and may("receipts:read"):
        return (f"Making {whose} expense statement for {_month(month)}. Use Print or save as PDF on it.",
                {"title": "Report", "links": [], "go": "report:family"})
    if chat in ("hello", "meet", "who") or GREETING.match(text):
        hi = {"meet": f"Nice to meet you{', ' + met if met else ' too'}. I'm NDC Assist.",
              "who": "I'm NDC Assist, an AI assistant for the Business Office."}.get(chat, "Hi, I'm NDC Assist.")
        return (f"{hi} Ask me about {whose} expenses, receipts, card transactions, exceptions and the "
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
