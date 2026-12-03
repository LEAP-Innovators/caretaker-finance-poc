// Ask: a floating button on every tab opens a chat about spending. Each question gets one answer from saved bills,
// with the bills behind it as links (a link opens the bill on Receipts; the chat stays open beside it).
// The answer and its figures come from POST /chat (app/summarizer). While it is worked out: a turning orb and a short
// line saying what is being done; then the answer word by word and "How I worked this out", the look-ups that really ran.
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
  const phone = () => matchMedia("(max-width: 600px)").matches;
  // On a touch screen, putting the cursor in the box opens the keyboard over the chat: only when asked for.
  const touch = () => matchMedia("(pointer: coarse)").matches;
  // What happens on the server, in order: the question is read, the bills are looked up, every figure is checked.
  const PHASES = [[0, "Reading your question…"], [1200, "Looking through saved bills…"],
    [2800, "Checking every figure against the bills…"]];
  const SETTLE = 450;  // the orb shows at least this long, so a quick answer does not flicker
  const OPEN_BILLS = 3;  // up to this many bills show at once; more stay folded under their heading
  const panel = $("chat");
  const launcher = $("chat-launcher");
  const thread = $("chat-thread");
  // Screen readers hear "working" once and then the answer, not every phrase of the animation.
  const live = el("p", { className: "visually-hidden" });
  live.setAttribute("aria-live", "polite");
  panel.append(live);
  let asking = 0;
  let timers = [];
  const stopTimers = () => { timers.forEach(clearTimeout); timers = []; };

  function status(text, tone = "") {
    const node = $("ask-status");
    node.className = `status ${tone === "error" ? "error" : ""}`;
    node.replaceChildren();
    if (!text) return;
    if (tone === "error") node.insertAdjacentHTML("beforeend", ERROR_ICON);
    node.append(el("span", { textContent: text }));
  }

  function busy(on) {
    const button = $("ask-button");
    button.disabled = on;
    button.setAttribute("aria-label", on ? "Asking…" : "Ask");
  }

  // Three questions to start from, about the person picked at the top.
  function examples() {
    const name = personName();
    $("chat-about").textContent = name ? `About ${name}, from saved bills` : "";
    $("question").placeholder = name ? `Ask about ${name}'s spending` : "Ask about spending";
    const list = name ? [`How much did ${name} spend in November 2026?`, `How much went on groceries for ${name} in November 2026?`,
      `Which shop cost the most for ${name} in November 2026?`] : [];
    $("ask-examples").replaceChildren(...list.map((text) => {
      const button = el("button", { type: "button", className: "btn outline sm", textContent: text });
      button.addEventListener("click", () => { $("question").value = text; ask(); });
      return button;
    }));
  }

  const toEnd = (node) => node.scrollIntoView({ behavior: still() ? "auto" : "smooth", block: "end" });
  // An answer is read from its start: the question goes to the top of the chat, the answer right under it.
  const toStart = (node) => node.scrollIntoView({ behavior: still() ? "auto" : "smooth", block: "start" });

  // A new turn: the question on the right, and the orb with the first phrase on the left.
  function addTurn(question) {
    const orb = el("span", { className: "orb working", ariaHidden: "true" });
    const thinking = el("p", { className: "thinking working", ariaHidden: "true" });
    const body = el("div", { className: "msg-body" }, thinking);
    const bot = el("div", { className: "msg-bot" }, orb, body);
    const mine = el("p", { className: "msg-user", textContent: question });
    $("chat-messages").append(mine, bot);
    const phrase = (text) => thinking.replaceChildren(el("span", { className: "phrase", textContent: text }));
    for (const [after, text] of PHASES) timers.push(setTimeout(() => phrase(text), after));
    live.textContent = "Working on your answer.";
    toEnd(bot);
    return { mine, bot, orb, thinking, body };
  }

  // The words come in one after another, quickly; the whole text is in the page from the start for screen readers.
  function reveal(node, text) {
    if (still()) { node.textContent = text; return; }
    const words = text.split(/(\s+)/);
    const step = Math.min(35, 900 / Math.max(1, words.length / 2));
    let n = 0;
    node.replaceChildren(...words.map((part) => {
      if (!part.trim()) return part;
      const word = el("span", { className: "word", textContent: part });
      word.style.animationDelay = `${Math.round(n++ * step)}ms`;
      return word;
    }));
  }

  const folded = (title, open, ...children) =>
    el("details", { className: "worked", open }, el("summary", { textContent: title }), ...children);

  function billRow(bill) {
    const link = app.billLink(bill, "See bill");
    link.addEventListener("click", () => { if (phone()) panel.hidePopover(); });
    return el("li", {},
      el("span", { className: "what" }, el("span", { className: "when", textContent: `${day(bill.bill_date)} · ` }), bill.shop),
      el("span", { className: "figure", textContent: money(bill.total_cents) }), link);
  }

  function showAnswer(turn, reply) {
    stopTimers();
    turn.orb.className = "orb done";
    turn.thinking.remove();
    const text = el("p", { className: "answer-text" });
    text.classList.toggle("cant-see", !reply.figures.length && !reply.bills.length);
    reveal(text, reply.answer);
    turn.body.append(text);
    const steps = reply.steps ?? [];
    if (steps.length) {
      turn.body.append(folded("How I worked this out", false,
        el("ol", {}, ...steps.map((step) => el("li", { textContent: step })))));
    }
    if (reply.bills.length) {
      const title = reply.bills.length === 1 ? "The bill behind this answer" : `The ${reply.bills.length} bills behind this answer`;
      turn.body.append(folded(title, reply.bills.length <= OPEN_BILLS,
        el("ul", { className: "bill-list" }, ...reply.bills.map(billRow))));
    }
    live.textContent = reply.answer;
    toStart(turn.mine);
  }

  // A failed question leaves the chat as it was, with the question back in the box to try again.
  function failTurn(turn, error) {
    stopTimers();
    turn.mine.remove();
    turn.bot.remove();
    live.textContent = "";
    status(say(error), "error");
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
    status("");
    $("question").value = "";
    const turn = addTurn(question);
    const settled = new Promise((done) => setTimeout(done, still() ? 0 : SETTLE));
    try {
      const reply = await api("/chat", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ question, person_id: person() || null }),
      });
      await settled;
      if (ticket !== asking) return;
      showAnswer(turn, reply);
    } catch (error) {
      if (ticket !== asking) return;
      failTurn(turn, error);
      $("question").value = question;
    } finally {
      if (ticket === asking) {
        busy(false);
        if (panel.matches(":popover-open") && !touch()) $("question").focus({ preventScroll: true });
      }
    }
  }

  $("ask-form").addEventListener("submit", (event) => { event.preventDefault(); ask(); });
  $("question").addEventListener("input", () => $("f-question").classList.remove("invalid"));

  // Opening puts the cursor in the question; closing gives focus back to the button. Esc closes it too.
  panel.addEventListener("toggle", (event) => {
    const open = event.newState === "open";
    launcher.classList.toggle("open", open);
    launcher.setAttribute("aria-label", open ? "Close the chat" : "Ask about spending");
    if (open) {
      (touch() ? panel : $("question")).focus({ preventScroll: true });
      thread.scrollTop = thread.scrollHeight;
    } else if (panel.contains(document.activeElement) || document.activeElement === document.body) {
      launcher.focus({ preventScroll: true });
    }
  });
  document.addEventListener("askreconciliation", event => {
    panel.showPopover();
    if ($("question").disabled) return;
    $("question").value = `Summarize reconciliation for ${event.detail}.`;
    ask();
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.preventDefault(); panel.hidePopover(); }
  });

  // A new person: the chat was about someone else, so it starts again; the examples follow the new person.
  document.addEventListener("personchange", () => {
    asking++;
    stopTimers();
    busy(false);
    status("");
    live.textContent = "";
    $("chat-messages").replaceChildren();
    $("question").value = "";
    examples();
  });
})();
