// Ask tab: one question about spending, one answer from saved bills, and the bills behind it as links.
// The answer and its figures come from POST /chat (app/summarizer); a bill link opens it on the Receipts tab.
(() => {
  const { api, el, money, person, personName } = window.app;
  const $ = (id) => document.getElementById(id);
  const MESSAGES = {
    invalid_question: "Type a question first, in up to 500 characters.",
    not_allowed: "You can't ask questions here.",
    person_not_allowed: "You can't ask about this person.",
    workflow_too_slow: "That took too long. Try again.",
  };
  const say = (error) => MESSAGES[error.reason] ?? "The question service did not answer. Try again.";
  const ERROR_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>';
  const dayFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const day = (iso) => dayFormat.format(new Date(`${iso}T00:00:00Z`));
  const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  let asking = 0;

  function status(text, tone = "") {
    const node = $("ask-status");
    node.className = `status grow ${tone === "error" ? "error" : ""}`;
    node.replaceChildren();
    if (!text) return;
    if (tone === "error") node.insertAdjacentHTML("beforeend", ERROR_ICON);
    node.append(el("span", { textContent: text }));
  }

  function busy(on) {
    const button = $("ask-button");
    button.disabled = on;
    button.replaceChildren(...(on ? [el("span", { className: "spinner", ariaHidden: "true" })] : []), on ? "Asking…" : "Ask");
  }

  // Three questions to start from, about the person picked at the top.
  function examples() {
    const name = personName();
    const list = name ? [`How much did ${name} spend in November?`, `How much went on groceries for ${name} in November?`,
      `Which shop cost the most for ${name} in November?`] : [];
    $("ask-examples").replaceChildren(...list.map((text) => {
      const button = el("button", { type: "button", className: "btn outline sm", textContent: text });
      button.addEventListener("click", () => { $("question").value = text; ask(); });
      return button;
    }));
  }

  function cell(className, label, ...children) {
    const td = el("td", { className }, ...children);
    td.dataset.label = label;
    return td;
  }

  function showAnswer(question, reply) {
    const card = $("answer");
    $("answer-question").textContent = question;
    const text = $("answer-text");
    text.textContent = reply.answer;
    text.classList.toggle("cant-see", !reply.figures.length && !reply.bills.length);
    $("answer-bills").hidden = !reply.bills.length;
    $("answer-bills-head").textContent = reply.bills.length === 1 ? "The bill behind this answer" : `The ${reply.bills.length} bills behind this answer`;
    $("answer-rows").replaceChildren(...reply.bills.map((bill) => el("tr", {},
      cell("nowrap", "Date", day(bill.bill_date)),
      cell("cell-main", "Shop", bill.shop),
      cell("num", "Bill total", money(bill.total_cents)),
      cell("num", "", app.billLink(bill, "See bill")))));
    card.hidden = false;
    card.classList.remove("enter");
    void card.offsetWidth;
    if (!still()) card.classList.add("enter");
    text.tabIndex = -1;
    text.focus({ preventScroll: true });
    card.scrollIntoView({ behavior: still() ? "auto" : "smooth", block: "nearest" });
  }

  async function ask() {
    const question = $("question").value.trim();
    $("f-question").classList.remove("invalid");
    $("h-question").replaceChildren();
    if (!question) {
      $("f-question").classList.add("invalid");
      $("h-question").insertAdjacentHTML("beforeend", ERROR_ICON);
      $("h-question").append(el("span", { textContent: "Type a question first." }));
      $("question").focus();
      return;
    }
    const ticket = ++asking;
    busy(true);
    status("Looking at the saved bills. This can take a few seconds.");
    try {
      const reply = await api("/chat", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ question, person_id: person() || null }),
      });
      if (ticket !== asking) return;
      status("");
      showAnswer(question, reply);
    } catch (error) {
      if (ticket === asking) status(say(error), "error");
    } finally {
      if (ticket === asking) busy(false);
    }
  }

  $("ask-form").addEventListener("submit", (event) => { event.preventDefault(); ask(); });
  $("question").addEventListener("input", () => $("f-question").classList.remove("invalid"));

  // A new person: the last answer was about someone else, so it goes; the examples follow the new person.
  document.addEventListener("personchange", () => {
    asking++;
    busy(false);
    status("");
    $("answer").hidden = true;
    $("question").value = "";
    $("question").placeholder = personName() ? `For example: How much did ${personName()} spend in November?` : "";
    examples();
  });
})();
