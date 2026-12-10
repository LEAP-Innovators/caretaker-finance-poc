"""Opening a page from the chat (app/summarizer/pages.py). On live, "can i see policies page" was turned away as off
topic and "Open policy page?" was answered "I can't change anything from here": NDC Assist is the first screen and
its pages open only from a link in an answer, so a person had no way to reach Policies."""
import pytest

from app.summarizer import pages, turn
from app.summarizer.guards import NO_CHANGE
from app.summarizer.turn import Reply

from .test_chat import scripted  # noqa: F401  (the fixture)


@pytest.mark.parametrize("question, page", [
    ("can i see policies page", "policies"),
    ("Open policy page?", "policies"),
    ("open the policies", "policies"),
    ("Take me to reconciliation", "reconcile"),
    ("go to the exceptions page", "reconcile"),
    ("Open receipts", "receipts"),
    ("show me the receipts tab", "receipts"),
    ("Please open the card statements screen", "reconcile"),
])
def test_a_page_request_names_its_page(question, page):
    assert pages.asked(question) == page


@pytest.mark.parametrize("question", [
    "Show me the policy on haircuts",          # a question about the policies, for the model
    "open the Walmart receipt",                # a receipt, not the page
    "How much did we spend on groceries?",
    "Show the exceptions for November 2026.",  # the helper's question: the exceptions card in the chat
    "show me the exceptions",                  # answered in the chat, where each can be handled
    "open receipts and reconciliation",        # two pages: not one to open
    "Can the fund pay for gift cards?",
    "show the family statement",
])
def test_a_question_is_not_a_page_request(question):
    assert pages.asked(question) is None


def test_the_chat_opens_the_page_asked_for_without_asking_the_model(client, scripted):
    def never(messages, specs):
        raise AssertionError("the model was asked")
    scripted["model"] = never
    body = client.post("/chat", json={"question": "can i see policies page", "person_id": "p_a",
                                      "month": "2026-11"}).json()
    assert body["answer"] == "Opening the Policies page."
    assert body["summary"]["go"] == "policies"
    assert body["summary"]["links"] == [{"label": "Open Policies", "page": "policies", "month": "2026-11"}]
    link = next(c for c in body["a2ui"]["createSurface"]["components"] if c["id"] == "link")
    assert link["action"]["event"]["name"] == "open_page"
    # Kept like any chat: opened again, the link is there (and the page is not opened again by itself).
    again = client.get(f"/chats/{body['conversation_id']}?person_id=p_a").json()
    assert again["messages"][-1]["summary"]["links"][0]["page"] == "policies"


def test_a_page_the_caller_may_not_see_is_not_offered(client, scripted, monkeypatch):
    from app import access
    real = access.Caller.may
    monkeypatch.setattr(access.Caller, "may", lambda self, p: p != "safe:read" and real(self, p))
    scripted["model"] = lambda messages, specs: Reply("OFF_TOPIC")
    body = client.post("/chat", json={"question": "open the policies page", "person_id": "p_a"}).json()
    assert body["summary"] is None and "Policies" not in body["answer"]


def test_a_reply_that_turned_a_page_away_opens_it_instead(client, scripted):
    """"Can I see the policies?" says no page word: the model decides, and a refusal becomes the page."""
    for mark in ("OFF_TOPIC", "CHANGE_REQUEST"):
        scripted["model"] = lambda messages, specs, mark=mark: Reply(mark)
        body = client.post("/chat", json={"question": "Can I see the policies?", "person_id": "p_a"}).json()
        assert body["answer"] == "Opening the Policies page." and body["summary"]["go"] == "policies", body


def test_i_cant_change_anything_links_to_where_the_change_is_made(client, scripted):
    """"Use the Receipts or Reconciliation tab" named tabs a person on the first screen cannot see: the reply now says
    "page" and links to both."""
    assert NO_CHANGE.endswith("Use the Receipts or Reconciliation page to make the change.")
    scripted["model"] = lambda messages, specs: Reply("CHANGE_REQUEST")
    body = client.post("/chat", json={"question": "Delete the Walmart receipt", "person_id": "p_a"}).json()
    assert body["answer"] == NO_CHANGE
    assert [link["page"] for link in body["summary"]["links"]] == ["receipts", "reconcile"]
    assert "go" not in body["summary"]  # nothing opens by itself: the person picks


ALL = lambda permission: True  # noqa: E731  (a caretaker's checks, all allowed)


@pytest.mark.parametrize("question", ["hi", "Hello!", "What can you do?", "Who are you?", "help", "how does this work"])
def test_a_greeting_says_what_the_chat_does_and_links_the_pages(question):
    """"hi" and "What can you do?" were answered "I can only help with ...": a client's first words, turned away."""
    text, picture = pages.respond(question, "Agnes Ellis", "2026-11", ALL)
    assert text.startswith("Hi, I'm NDC Assist.") and "Agnes Ellis's" in text and "Tap +" in text
    assert [link["page"] for link in picture["links"]] == ["receipts", "reconcile", "policies"]
    assert "go" not in picture


@pytest.mark.parametrize("question, opens", [
    # On live "Hii there" was turned away: "I can only help with Agnes Ellis's expenses ...". A doubled letter, a
    # typo or a "there" after the hello must still be a hello.
    ("Hii there", "Hi, I'm NDC Assist."), ("heyyy", "Hi, I'm NDC Assist."), ("Helloooo!!", "Hi, I'm NDC Assist."),
    ("Good morninggg", "Hi, I'm NDC Assist."), ("hey there, what can you do?", "Hi, I'm NDC Assist."),
    ("Hi Agnes", "Hi, I'm NDC Assist."), ("hello NDC Assist", "Hi, I'm NDC Assist."),
    ("\U0001f44b", "Hi, I'm NDC Assist."), ("hi there, I need help", "Hi, I'm NDC Assist."),
    ("Hii, can you help me?", "Hi, I'm NDC Assist."), ("could you help me please", "Hi, I'm NDC Assist."),
    ("Nice to meet you", "Nice to meet you too."),
    ("Are you a bot?", "I'm NDC Assist, an AI assistant"), ("what's your name", "I'm NDC Assist, an AI assistant"),
])
def test_small_talk_gets_a_friendly_reply_that_says_what_the_chat_does(question, opens):
    text, picture = pages.respond(question, "Agnes Ellis", "2026-11", ALL)
    assert text.startswith(opens) and "Agnes Ellis's" in text and "Tap +" in text
    assert [link["page"] for link in picture["links"]] == ["receipts", "reconcile", "policies"]


@pytest.mark.parametrize("question, reply", [
    ("thank u so much", "You're welcome."), ("Thanks NDC Assist!", "You're welcome."), ("ty", "You're welcome."),
    ("hi how are you?", "I'm well, thanks for asking."), ("How r u", "I'm well, thanks for asking."),
    ("whats up", "I'm well, thanks for asking."),
    ("bye", "Goodbye."), ("good night", "Goodbye."), ("thats all for now", "Goodbye."), ("thanks, bye!", "Goodbye."),
    ("ok", "Ask me anything"), ("ok cool", "Ask me anything"), ("got it", "Ask me anything"), ("good", "Ask me anything"),
])
def test_thanks_goodbye_and_ok_are_answered_kindly(question, reply):
    text, picture = pages.respond(question, "Agnes Ellis", "2026-11", ALL)
    assert text.startswith(reply) and picture is None and "only help" not in text


@pytest.mark.parametrize("question", [
    "hello what needs my attention", "hi, any missing receipts?", "Hi Bernard", "yes", "no", "tell me a joke",
    "how are the groceries this month", "Is it good?", "thanks, and what about October?",
])
def test_small_talk_with_a_question_in_it_still_goes_to_the_model(question):
    assert pages.small_talk(question, "Agnes Ellis") is None
    assert pages.respond(question, "Agnes Ellis", "2026-11", ALL) is None


def test_the_off_topic_reply_suggests_a_question_to_ask():
    from app.summarizer.guards import off_topic
    assert off_topic("Agnes Ellis").startswith("I can only help with Agnes Ellis's expenses")
    assert off_topic("Agnes Ellis").endswith('Try asking "What needs my attention?"')


# On 9 Dec a run of 62 everyday messages on the local chat turned these away as off topic, or answered "I can't change
# anything from here". Each now has a reply that says what is true of the app.
@pytest.mark.parametrize("question, opens", [
    ("sorry", "No problem."), ("oops", "No problem."), ("never mind", "No problem."), ("wait", "No problem."),
    ("Hello, I'm Sarah from NDC", "Nice to meet you, Sarah."), ("this is Tom from finance", "Nice to meet you, Tom."),
    ("can you speak spanish?", "I answer in English for now."),
    ("what time is it", "I can't tell the time, but the page is showing November 2026."),
    ("what month is it", "I can't tell the time, but the page is showing November 2026."),
    ("who made this?", "I'm NDC Assist, a proof of concept"), ("are you ChatGPT?", "I'm NDC Assist, a proof of concept"),
    ("is my data safe?", "Your records stay in NDC Assist's own database."),
    ("where does the data come from?", "From three places:"),
    ("how accurate are you?", "Every figure I give comes from a look-up"),
    ("why is the bar orange?", "On the home card, green is transactions reconciled"),
    ("start over", "Tap New chat at the top"), ("new chat", "Tap New chat at the top"),
    ("delete this chat", "Open your chats with the menu button"), ("undo", "Nothing in the chat changes the records"),
    ("export to excel", "I can't export to Excel yet."), ("email this to her family", "I can't send messages."),
    ("what does reconciled mean", "\"Reconciled\" means a transaction backed by a receipt"),
    ("what's an exception", "\"Exception\" means something a person must review"),
    ("what is a spending variance", "\"Spending variance\" means an expense category far above a usual month"),
    ("what does the balance mean", "\"Balance\" means resident funds left"),
    ("What is SAFE", "SAFE is the company policy library."), ("what is MCP", "MCP is Model Context Protocol"),
])
def test_everyday_messages_get_a_true_reply_instead_of_off_topic(question, opens):
    text, _ = pages.respond(question, "Agnes Ellis", "2026-11", ALL)
    assert text.startswith(opens), text
    assert "I can only help" not in text and "I can't change anything" not in text


@pytest.mark.parametrize("question", ["print", "download the receipts", "save as pdf"])
def test_print_makes_the_expense_statement_that_prints(question):
    text, picture = pages.respond(question, "Agnes Ellis", "2026-11", ALL)
    assert picture["go"] == "report:family" and "Print or save as PDF" in text


@pytest.mark.parametrize("question", ["why?", "explain that", "I don't understand", "what does that mean",
                                      "more detail please", "go on", "and?", "can you repeat that", "huh"])
def test_a_follow_up_goes_to_the_model_after_an_answer_and_is_explained_before_one(question):
    assert pages.respond(question, "Agnes Ellis", "2026-11", ALL, earlier=True) is None
    text, _ = pages.respond(question, "Agnes Ellis", "2026-11", ALL, earlier=False)
    assert text.startswith("There's nothing to explain yet.")


@pytest.mark.parametrize("question", [
    # questions about the records keep going to the model, even when they use a word from the glossary
    "what are the exceptions?", "what is the balance?", "what is the spending variance this month?",
    "what is safe to buy for her?", "I am looking for the Walmart receipt", "is the Kroger receipt a duplicate?",
    "explain the Kroger mismatch", "who is Agnes?", "what's her balance", "fix the exceptions",
])
def test_a_question_about_the_records_still_goes_to_the_model(question):
    assert pages.respond(question, "Agnes Ellis", "2026-11", ALL, earlier=True) is None


@pytest.mark.parametrize("question", ["why?", "I don't understand", "go on", "anything else?", "show me", "and?"])
def test_a_follow_up_reaches_the_model_said_in_full(question):
    """Given only "why?", the model turned it away as off topic, and the answers after that drifted into policy quotes."""
    said = pages.for_model(question, earlier=True)
    assert said.startswith(f'The person replied "{question}" to your previous answer.') and "same look-up again" in said
    assert pages.for_model(question, earlier=False) == question
    assert pages.for_model("How much at Walmart?", earlier=True) == "How much at Walmart?"


@pytest.mark.parametrize("last, opens", [
    ("I can only help with Agnes Ellis's expenses, receipts, transactions, exceptions and the policies.",
     "I'm built only for Agnes Ellis's expenses"),
    ("I can only answer about Agnes Ellis here. To ask about another resident, pick them at the top of the page.",
     "Each chat is about the resident picked at the top of the page"),
    (NO_CHANGE, "The chat only reads the records."),
])
def test_why_after_a_refusal_gives_the_reason_not_the_records(last, opens):
    """"tell me a joke", then "why?", was answered with the six open exceptions."""
    for question in ("why?", "I don't understand", "go on"):
        text, _ = pages.respond(question, "Agnes Ellis", "2026-11", ALL, earlier=True, last=last)
        assert text.startswith(opens)
        again, _ = pages.respond("go on", "Agnes Ellis", "2026-11", ALL, earlier=True, last=text)
        assert again == text  # a second "go on" keeps the reason, never jumps to the records
    assert pages.respond("why?", "Agnes Ellis", "2026-11", ALL, earlier=True, last="Agnes Ellis has six open ...") is None


def test_the_model_is_told_to_answer_follow_ups_and_to_show_exceptions_to_fix():
    from app.summarizer.guards import RULES
    assert "is about this work: never OFF_TOPIC and never CHANGE_REQUEST" in RULES
    assert '"resolve the exceptions" asks what needs attention: answer with open_flags' in RULES


@pytest.mark.parametrize("question, page, words", [
    # The + menu's own words, so the person finds what the answer names.
    ("How do I scan a receipt?", "scan", "choose Scan a receipt photo"),
    ("how can i upload a bill", "scan", "choose Scan a receipt photo"),
    ("How do I import a card statement?", "statement", "choose Reconcile transactions (CSV)"),
    ("How do I add a new policy?", "policies", "Policies page"),
])
def test_a_how_to_is_answered_with_the_button_that_does_it(question, page, words):
    """"How do I scan a receipt?" and "How do I add a new policy?" were turned away as off topic."""
    text, picture = pages.respond(question, "Agnes Ellis", "2026-11", ALL)
    assert words in text and [link["page"] for link in picture["links"]] == [page] and "go" not in picture


@pytest.mark.parametrize("question, go", [
    ("take me home", "home"), ("go back", "home"), ("home", "home"),
    ("Make a family statement", "report:family"), ("Print the statement", "report:family"),
    ("show expenses over 6 months", "report:trend"),
])
def test_home_and_the_reports_are_done_as_asked(question, go):
    """"Make a family statement" was answered by the model with August to November ($846.23), not the statement the +
    menu makes; "take me home" was turned away."""
    assert pages.respond(question, "Agnes Ellis", "2026-11", ALL)[1]["go"] == go


@pytest.mark.parametrize("question", [
    "How much did we spend on groceries?", "Which transactions have no receipt?", "Is the Millbrook receipt ok?",
    "Show me all receipts", "Why is pharmacy high this month?", "Can we charge a resident for a haircut?",
    "Hi, how much did Agnes spend at Walmart?", "What is on the family statement for $50?",
])
def test_a_question_still_goes_to_the_model(question):
    assert pages.respond(question, "Agnes Ellis", "2026-11", ALL) is None


def test_what_the_caller_may_not_do_is_not_offered():
    reader = lambda permission: permission in {"receipts:read", "reconcile:read", "summarizer:ask"}  # noqa: E731
    assert pages.respond("How do I scan a receipt?", "Agnes Ellis", "2026-11", reader) is None
    assert pages.respond("open the policies page", "Agnes Ellis", "2026-11", reader) is None
    assert [l["page"] for l in pages.respond("hi", "Agnes Ellis", "2026-11", reader)[1]["links"]] == ["receipts", "reconcile"]


def test_a_report_being_made_draws_no_empty_card(client, scripted):
    def never(messages, specs):
        raise AssertionError("the model was asked")
    scripted["model"] = never
    body = client.post("/chat", json={"question": "Make a family statement", "person_id": "p_a", "month": "2026-11"}).json()
    assert body["answer"] == "Making Agnes Ellis's expense statement for November 2026."
    assert body["summary"]["go"] == "report:family"
    assert "summary" not in {c["id"] for c in body["a2ui"]["createSurface"]["components"]}


def test_the_how_to_answers_name_the_plus_menu_as_it_is_labelled():
    """The first how-to answer said "choose Scan a receipt"; the + menu says "Scan a receipt photo"."""
    from pathlib import Path
    page = (Path(__file__).resolve().parents[2] / "app" / "web" / "index.html").read_text(encoding="utf-8")
    for action in ("scan", "statement"):
        assert f">{pages.ACTIONS[action][0]}</button>" in page


def test_the_model_is_told_the_pages_open_from_the_chat():
    assert "Policies" in turn.RULES or "pages" in turn.RULES
