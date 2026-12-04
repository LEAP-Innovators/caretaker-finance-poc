// Ask: a floating button on every tab opens a chat about spending. Each question gets one answer from saved bills,
// with the bills behind it as links. Conversations keep follow-ups ("and on groceries?"); New chat starts a fresh one.
// Past chats (titled by the first question) reopen with their answers, bills and "How I worked this out".
// + scans a bill photo into a Receipts draft (same flow as the Receipts tab).
(() => {
  const { api, el, money, person, personName } = window.app;
  const $ = (id) => document.getElementById(id);
  const MESSAGES = {
    invalid_question: "Type a question first, in up to 500 characters.",
    not_allowed: "You can't ask questions here.",
    person_not_allowed: "You can't ask about this resident.",
    conversation_not_found: "That chat was not found.",
    conversation_person_mismatch: "That chat is about someone else. Start a new chat.",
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
  const PHASES = [[0, "Reading your question…"], [1200, "Looking through saved bills…"],
    [2800, "Checking every figure against the bills…"]];
  // Reading a bill photo in the chat: the same steps as the Receipts tab, said the same plain way.
  const SCAN_PHASES = [[0, "Reading the bill…"], [1500, "Finding the shop, date and total…"],
    [4000, "Sorting each item into a category…"]];
  const SETTLE = 450;
  const OPEN_BILLS = 3;
  const panel = $("chat");
  const launcher = $("chat-launcher");
  const thread = $("chat-thread");
  const live = el("p", { className: "visually-hidden" });
  live.setAttribute("aria-live", "polite");
  panel.append(live);
  let asking = 0;
  let timers = [];
  let conversationId = null;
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
    $("chat-add").disabled = on;
    button.setAttribute("aria-label", on ? "Asking…" : "Ask");
  }

  function welcomeVisible(show) {
    $("chat-welcome").hidden = !show;
  }

  function examples() {
    const name = personName();
    $("chat-about").textContent = name ? `About ${name}, from saved bills` : "";
    $("question").placeholder = name ? `Ask about ${name}'s spending` : "Ask about spending";
    const list = name ? [`How much did ${name} spend in November 2026?`, `How much went on groceries for ${name} in November 2026?`,
      `Which shop cost the most for ${name} in November 2026?`, `Can the fund pay for gift cards?`] : [];
    $("ask-examples").replaceChildren(...list.map((text) => {
      const button = el("button", { type: "button", className: "btn outline sm", textContent: text });
      button.addEventListener("click", () => { $("question").value = text; ask(); });
      return button;
    }));
  }

  // Scroll inside #chat-thread only — scrollIntoView can move the page behind the popover.
  const scrollThread = (top, smooth = !still()) => {
    thread.scrollTo({ top: Math.max(0, top), behavior: smooth ? "smooth" : "auto" });
  };
  const toEnd = (node) => {
    const top = node.offsetTop + node.offsetHeight - thread.clientHeight + 24;
    scrollThread(top);
  };
  const toStart = (node) => scrollThread(node.offsetTop - 16);

  function addTurn(question, phases = PHASES) {
    const orb = el("span", { className: "orb working", ariaHidden: "true" });
    const thinking = el("p", { className: "thinking working", ariaHidden: "true" });
    const body = el("div", { className: "msg-body" }, thinking);
    const bot = el("div", { className: "msg-bot" }, orb, body);
    const mine = typeof question === "string" ? el("p", { className: "msg-user", textContent: question }) : question;
    $("chat-messages").append(mine, bot);
    welcomeVisible(false);
    const phrase = (text) => thinking.replaceChildren(el("span", { className: "phrase", textContent: text }));
    for (const [after, text] of phases) timers.push(setTimeout(() => phrase(text), after));
    live.textContent = "Working on your answer.";
    toEnd(bot);
    return { mine, bot, orb, thinking, body };
  }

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

  const folded = (title, open, ...children) => {
    const node = el("details", { className: "worked", open }, el("summary", { textContent: title }), ...children);
    node.addEventListener("toggle", () => {
      if (!node.open) return;
      requestAnimationFrame(() => {
        const top = node.offsetTop - 12;
        const bottom = node.offsetTop + node.offsetHeight;
        if (top < thread.scrollTop) scrollThread(top);
        else if (bottom > thread.scrollTop + thread.clientHeight) {
          scrollThread(bottom - thread.clientHeight + 12);
        }
      });
    });
    return node;
  };

  function billRow(bill) {
    const link = app.billLink(bill, "See bill");
    link.addEventListener("click", () => { if (phone()) panel.hidePopover(); });
    return el("li", {},
      el("span", { className: "what" }, el("span", { className: "when", textContent: `${day(bill.bill_date)} · ` }), bill.shop),
      el("span", { className: "figure", textContent: money(bill.total_cents) }), link);
  }

  // An answer arrives as an A2UI surface (app/summarizer/a2ui.py); A2UI.render draws it with this page's look.
  // "See bill" comes back as an A2UI action, and opens that bill on the Receipts tab.
  function surface(reply, animate) {
    if (!reply.a2ui || !window.A2UI) return null;
    return window.A2UI.render(reply.a2ui, {
      text: (node, value, meta) => { if (meta.role === "answer" && animate) reveal(node, value); else node.textContent = value; },
      fold: folded,
      onAction: ({ action }) => {
        if (action.name !== "open_bill") return;
        if (phone()) panel.hidePopover();
        app.showBill(action.context);
      },
    });
  }

  function showAnswer(turn, reply, animate = true) {
    stopTimers();
    if (turn.orb) turn.orb.className = "orb done";
    if (turn.thinking) turn.thinking.remove();
    const drawn = surface(reply, animate);
    if (drawn) {
      turn.body.append(drawn);
      live.textContent = reply.answer;
      if (animate && turn.mine) toStart(turn.mine);
      return;
    }
    // No surface (an older answer): the same answer drawn directly.
    const text = el("p", { className: "answer-text" });
    text.classList.toggle("cant-see", !reply.figures.length && !reply.bills.length);
    if (animate) reveal(text, reply.answer);
    else text.textContent = reply.answer;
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
    if (animate && turn.mine) toStart(turn.mine);
  }

  function paintSaved(messages) {
    $("chat-messages").replaceChildren();
    welcomeVisible(!messages.length);
    for (const msg of messages) {
      const mine = el("p", { className: "msg-user", textContent: msg.question });
      const orb = el("span", { className: "orb done", ariaHidden: "true" });
      const body = el("div", { className: "msg-body" });
      const bot = el("div", { className: "msg-bot" }, orb, body);
      $("chat-messages").append(mine, bot);
      showAnswer({ mine, bot, orb, thinking: null, body }, msg, false);
    }
    scrollThread(thread.scrollHeight, false);
  }

  function failTurn(turn, error) {
    stopTimers();
    turn.mine.remove();
    turn.bot.remove();
    live.textContent = "";
    if (!$("chat-messages").children.length) welcomeVisible(true);
    status(say(error), "error");
  }

  function markActive(id) {
    for (const button of $("chat-list").querySelectorAll("button")) {
      button.classList.toggle("active", button.dataset.id === id);
    }
  }

  async function refreshList() {
    const empty = $("chat-list-empty");
    empty.textContent = "No past chats for this resident yet.";
    try {
      const who = person();
      const rows = await api(who ? `/chats?person_id=${encodeURIComponent(who)}` : "/chats");
      const list = $("chat-list");
      list.replaceChildren(...rows.map((row) => {
        const button = el("button", {
          type: "button", className: "chat-list-item",
          textContent: row.title, title: row.title,
        });
        button.dataset.id = row.conversation_id;
        if (row.conversation_id === conversationId) button.classList.add("active");
        button.addEventListener("click", () => openConversation(row.conversation_id));
        return button;
      }));
      empty.hidden = rows.length > 0;
    } catch {
      empty.hidden = false;
      empty.textContent = "Could not load past chats.";
    }
  }

  async function openConversation(id) {
    const ticket = ++asking;
    stopTimers();
    busy(true);
    status("");
    try {
      const found = await api(`/chats/${encodeURIComponent(id)}`);
      if (ticket !== asking) return;
      conversationId = found.conversation_id;
      paintSaved(found.messages || []);
      markActive(conversationId);
    } catch (error) {
      if (ticket !== asking) return;
      status(say(error), "error");
    } finally {
      if (ticket === asking) busy(false);
    }
  }

  function newChat() {
    asking++;
    stopTimers();
    busy(false);
    status("");
    live.textContent = "";
    conversationId = null;
    $("chat-messages").replaceChildren();
    $("question").value = "";
    welcomeVisible(true);
    markActive(null);
    examples();
    if (panel.matches(":popover-open") && !touch()) $("question").focus({ preventScroll: true });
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
        body: JSON.stringify({
          question, person_id: person() || null,
          conversation_id: conversationId || null,
        }),
      });
      await settled;
      if (ticket !== asking) return;
      conversationId = reply.conversation_id;
      showAnswer(turn, reply);
      markActive(conversationId);
      refreshList();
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

  // + in the chat: a bill photo is read into a draft, the same way the Receipts tab does it. Nothing is saved here:
  // "Check and save" opens the draft on Receipts, where a person checks every field and saves it.
  function readSummary(draft) {
    const items = draft.items?.length ?? 0;
    const shop = draft.shop ? `a ${draft.shop} bill` : "a bill";
    const when = draft.bill_date ? ` from ${day(draft.bill_date)}` : "";
    const total = draft.total_cents == null ? "" : ` for ${money(draft.total_cents)}`;
    const look = draft.needs_check?.length ?? 0;
    return [`I read ${shop}${when}${total}, with ${items} ${items === 1 ? "item" : "items"}.`,
      draft.possible_duplicate_of?.length ? "It looks like a bill that is already saved." : "",
      look ? `${look} ${look === 1 ? "thing needs" : "things need"} a look before you save it.` : "Check it, then save it.",
    ].filter(Boolean).join(" ");
  }

  async function scanPhoto(file) {
    const who = person();
    if (!file || !who) return;
    const ticket = ++asking;
    busy(true);
    status("");
    const url = URL.createObjectURL(file);
    const mine = el("div", { className: "msg-user msg-photo" },
      el("img", { src: url, alt: "The bill photo you added" }), el("span", { textContent: `Scan this bill for ${personName()}` }));
    const turn = addTurn(mine, SCAN_PHASES);
    const settled = new Promise((done) => setTimeout(done, still() ? 0 : SETTLE));
    const form = new FormData();
    form.append("photo", file);
    form.append("person_id", who);
    try {
      const draft = await api("/receipts/scan", { method: "POST", body: form });
      await settled;
      if (ticket !== asking) return;
      stopTimers();
      turn.orb.className = "orb done";
      turn.thinking.remove();
      const summary = readSummary(draft);
      const text = el("p", { className: "answer-text" });
      reveal(text, summary);
      const check = el("button", { type: "button", className: "btn primary sm", textContent: "Check and save" });
      check.addEventListener("click", () => {
        panel.hidePopover();
        app.checkDraft({ person_id: who, draft, file });
      });
      turn.body.append(text, el("div", { className: "msg-actions" }, check));
      live.textContent = summary;
      toStart(turn.mine);
    } catch (error) {
      if (ticket !== asking) return;
      stopTimers();
      turn.mine.remove();
      turn.bot.remove();
      URL.revokeObjectURL(url);
      live.textContent = "";
      if (!$("chat-messages").children.length) welcomeVisible(true);
      status(app.receiptMessage ? app.receiptMessage(error) : "The bill service did not answer. Try again.", "error");
    } finally {
      if (ticket === asking) busy(false);
    }
  }

  $("chat-add").addEventListener("click", () => $("chat-photo").click());
  $("chat-photo").addEventListener("change", () => {
    const file = $("chat-photo").files[0];
    $("chat-photo").value = "";
    scanPhoto(file);
  });

  $("ask-form").addEventListener("submit", (event) => { event.preventDefault(); ask(); });
  $("question").addEventListener("input", () => $("f-question").classList.remove("invalid"));
  $("chat-new").addEventListener("click", newChat);

  panel.addEventListener("toggle", (event) => {
    const open = event.newState === "open";
    launcher.classList.toggle("open", open);
    launcher.setAttribute("aria-label", open ? "Close the chat" : "Ask about spending");
    if (open) {
      refreshList();
      (touch() ? panel : $("question")).focus({ preventScroll: true });
      scrollThread(thread.scrollHeight, false);
    } else if (panel.contains(document.activeElement) || document.activeElement === document.body) {
      launcher.focus({ preventScroll: true });
    }
  });
  // Keep wheel scrolling inside the chat, not the page behind the popover.
  panel.addEventListener("wheel", (event) => {
    if (!panel.matches(":popover-open") || event.ctrlKey) return;  // Ctrl + wheel still zooms the page
    const history = event.target.closest(".chat-history");
    const scroller = history || thread;
    const top = scroller.scrollTop;
    const max = scroller.scrollHeight - scroller.clientHeight;
    if (max <= 0) { event.preventDefault(); return; }
    // Firefox reports wheel steps in lines (deltaMode 1) or pages (2), not pixels.
    const step = event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? scroller.clientHeight : 1;
    const next = Math.min(max, Math.max(0, top + event.deltaY * step));
    if (next !== top) scroller.scrollTop = next;
    event.preventDefault();
  }, { passive: false });
  document.addEventListener("askreconciliation", event => {
    panel.showPopover();
    if ($("question").disabled) return;
    const month = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" })
      .format(new Date(`${event.detail}-01T00:00:00Z`));
    $("question").value = `Summarize reconciliation for ${month}.`;
    ask();
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.preventDefault(); panel.hidePopover(); }
  });

  document.addEventListener("personchange", () => {
    newChat();
    refreshList();
  });

  examples();
})();
