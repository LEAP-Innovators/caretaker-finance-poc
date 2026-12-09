// NDC Assist: the first screen (and, over a full page, the orb opens it); the home screen and the chat of the
// Business Office Helper. Each resident has their own chat: switching resident puts one chat away and brings the other
// back, so nothing read or typed for one resident ever shows for another.
//   Home      the resident's money this month (paid by card, and how much a saved bill backs), what is waiting,
//             quick starts, example questions and recent chats.
//   Chat      + scans a bill photo into a card to Save or Edit, or matches a card statement into a card that says
//             what needs a look. A question gets one answer from saved bills, with the bills behind it; follow-ups
//             stay in the same conversation. The back arrow goes home; a question asked from home starts a new chat.
//   Helpers   what this helper does, and whether each part is on right now (from /health).
//             While a bill card waits, typed words change it ("change the total to $52.73", app/web/changes.js).
// Nothing is saved without a person's tap: Save on a bill card (which then says who saved it, and when), or Edit to
// check every field on Receipts first.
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
  // Fixed markup only (never data): the small icons the cards and messages use.
  const ICON = {
    assist: '<path d="M3 14v-3a9 9 0 0 1 18 0v3"/><path d="M21 15a2 2 0 0 1-2 2h-1v-6h1a2 2 0 0 1 2 2zM3 15a2 2 0 0 0 2 2h1v-6H5a2 2 0 0 0-2 2z"/>',
    photo: '<path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2M7 12h10"/>',
    card: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h4"/>',
    check: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.5 2.5 2.5 4.5-5"/>',
    bill: '<path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><path d="M8 9h8M8 13h6"/>',
    flag: '<path d="M4 22V4a1 1 0 0 1 1-1h11l-2 4 2 4H5"/>',
    office: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M9 7h6M9 11h6M9 15h3"/>',
    admit: '<circle cx="9" cy="8" r="4"/><path d="M2 21a7 7 0 0 1 14 0M19 8v6M16 11h6"/>',
    papers: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h4M7 13h10M7 17h6"/>',
    payee: '<path d="M6 3h9l3 3v15H6z"/><path d="M9 9h6M9 13h6M9 17h4"/>',
    up: '<path d="M7 10v11H4a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1z"/><path d="M7 10l4-8a3 3 0 0 1 3 3v4h5.5a2 2 0 0 1 2 2.3l-1.4 8A2 2 0 0 1 18.1 21H7"/>',
    down: '<path d="M17 14V3h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1z"/><path d="M17 14l-4 8a3 3 0 0 1-3-3v-4H4.5a2 2 0 0 1-2-2.3l1.4-8A2 2 0 0 1 5.9 3H17"/>',
    learn: '<path d="M12 3v3M12 18v3M3 12h3M18 12h3"/><circle cx="12" cy="12" r="5"/>',
    trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6"/>',
  };
  const icon = (name, size = 16) => {
    const span = el("span", { className: "ico" });
    span.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name]}</svg>`;
    return span;
  };
  const utc = (iso) => new Date(`${iso}T00:00:00Z`);
  const dayFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const longDayFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "2-digit", year: "numeric", timeZone: "UTC" });
  const monthFormat = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
  const timeFormat = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });
  const day = (iso) => dayFormat.format(utc(iso));
  const longDay = (iso) => longDayFormat.format(utc(iso));
  const monthName = (month) => monthFormat.format(utc(`${month}-01`));
  const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  // On a touch screen, putting the cursor in the box opens the keyboard over the chat: only when asked for.
  const touch = () => matchMedia("(pointer: coarse)").matches;
  const PHASES = [[0, "Reading your question…"], [1200, "Looking through recorded receipts…"],
    [2800, "Checking every figure against the receipts…"]];
  const SCAN_PHASES = [[0, "Reading the receipt…"], [1500, "Finding the merchant, date and total…"],
    [4000, "Sorting each item into an expense category…"]];
  const STATEMENT_PHASES = [[0, "Reading the transactions…"], [1200, "Reconciling each transaction with a receipt…"],
    [3000, "Checking for exceptions…"]];
  const SETTLE = 450;
  const panel = $("chat");
  const thread = $("chat-thread");
  const live = el("p", { className: "visually-hidden" });
  live.setAttribute("aria-live", "polite");
  panel.append(live);
  let asking = 0;
  let timers = [];
  let conversationId = null;
  let mode = "home";
  let pendingDraft = null;  // a bill read in the chat and not saved yet: home shows it as ready to save
  let attached = null;  // a bill photo or card statement waiting in the box: {kind: "photo" | "card", file, thumb}
  let homeTicket = 0;
  const stopTimers = () => { timers.forEach(clearTimeout); timers = []; };
  const visible = () => app.shown("assist");
  const facility = panel.dataset.facility ?? "";
  const facilityId = panel.dataset.facilityId ?? "";

  function status(text, tone = "") {
    const node = $("ask-status");
    node.className = `status ${tone === "error" ? "error" : ""}`;
    node.replaceChildren();
    if (!text) return;
    if (tone === "error") node.insertAdjacentHTML("beforeend", ERROR_ICON);
    node.append(el("span", { textContent: text }));
  }

  function busy(on) {
    for (const id of ["ask-button", "chat-add", "quick-scan", "quick-statement"]) $(id).disabled = on;
    $("ask-button").setAttribute("aria-label", on ? "Working…" : "Ask");
  }

  // The header and what the screen shows: home, a chat, or the helpers.
  // The facility heads every screen, as in NDC Assist: its name and NDC number on home, its name under a chat's title.
  function header() {
    if (mode === "home") {
      $("org-name").textContent = facility;
      $("chat-about").textContent = facilityId;
    } else if (mode === "helpers") {
      $("chat-about").textContent = "Tools connected to your facility";
    } else {
      $("chat-about").textContent = facility;
    }
    $("question").placeholder = mode !== "thread" || !personName() ? "Ask a question or tell us what you need"
      : changing() ? "Ask to change an amount or a category" : `Ask a follow-up about ${personName()}`;
  }

  // The bill card waiting in this chat, if any: typed words can change it before it is saved.
  const changing = () => Boolean(pendingDraft && pendingDraft.person_id === person() && pendingDraft.parts?.card.isConnected);

  function setMode(next, title = "") {
    const was = mode;
    mode = next;
    const home = next === "home";
    $("assist-back").hidden = home;
    $("new-chat").hidden = home;
    $("org-name").hidden = !home;
    $("chat-title").hidden = home;
    $("chat-title").textContent = title;
    $("chat-welcome").hidden = !home;
    $("chat-messages").hidden = next !== "thread";
    $("helpers-view").hidden = next !== "helpers";
    $("ask-form").hidden = next === "helpers";
    $("helpers-pill-text").textContent = home ? "Helpers · On" : "Helper";
    $("helpers-pill").classList.toggle("compact", !home);
    panel.dataset.mode = next;
    header();
    if (was !== next && next !== "thread") thread.scrollTo({ top: 0 });
  }

  // A question asked from home begins a new chat; a follow-up stays in it. A scan or a statement always opens its own
  // chat (fresh = true), so it shows that bill or statement only, not earlier answers or saved bills.
  function startThread(title, fresh = false) {
    const goingOn = mode === "thread" && !fresh;  // a follow-up keeps the chat's own title
    if (!goingOn) {
      conversationId = null;
      $("chat-messages").replaceChildren();
    }
    setMode("thread", goingOn ? $("chat-title").textContent : title);
  }

  function goHome() {
    asking++;
    stopTimers();
    busy(false);
    status("");
    live.textContent = "";
    conversationId = null;
    $("chat-messages").replaceChildren();
    clearAttachment(true);
    $("question").value = "";
    $("f-question").classList.remove("invalid");
    $("h-question").replaceChildren();
    setMode("home");
    if (visible()) { refreshHome(); refreshList(); }  // closed: it loads when the orb opens it
  }

  // A scan, a statement, a list of what waits, or a report is kept as a chat too (POST /chats/note): it is in the side
  // list and opens again later (a list or a report as it stands then). Only the chat still open takes its id; a note
  // that cannot be saved costs nothing, the work itself is done.
  const notes = new Map();  // a scanned bill's draft_id -> its chat, so saving the bill updates the same chat
  async function keepNote(fields, ticket = asking) {
    try {
      const kept = await api("/chats/note", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ person_id: fields.person_id ?? person(), conversation_id: fields.chat_id ? null : conversationId, ...fields }),
      });
      if (ticket === asking && mode === "thread") { conversationId = kept.conversation_id; markOpen(); }
      refreshList();
      return kept;
    } catch {
      return null;
    }
  }

  // Scroll inside the chat only.
  const scrollThread = (top, smooth = !still()) => {
    thread.scrollTo({ top: Math.max(0, top), behavior: smooth ? "smooth" : "auto" });
  };
  const toEnd = (node) => scrollThread(node.offsetTop + node.offsetHeight - thread.clientHeight + 24);
  const toStart = (node) => scrollThread(node.offsetTop - 16);

  // What the person sent: a dark bubble, with the file it carries, and the time under it.
  function bubble(text, file = null, when = new Date()) {
    const parts = [];
    if (file) {
      const name = el("span", { className: "msg-file-name", textContent: file.name });
      const line = el("p", { className: "msg-file" }, file.thumb ? el("img", { src: file.thumb, alt: "" }) : icon(file.kind, 14), name);
      parts.push(line);
    }
    parts.push(el("p", { className: "msg-text", textContent: text }));
    const mine = el("div", { className: "msg-mine" }, el("div", { className: "msg-user" }, ...parts));
    if (when) mine.append(el("p", { className: "msg-time", textContent: timeFormat.format(when) }));
    return mine;
  }

  function botMessage(working) {
    const label = el("p", { className: `bot-label${working ? " working" : ""}` }, icon("assist", 14), el("span", { textContent: "NDC Assist" }));
    const thinking = working ? el("p", { className: "thinking working", ariaHidden: "true" }) : null;
    const body = el("div", { className: "msg-body" }, ...(thinking ? [thinking] : []));
    return { bot: el("div", { className: "msg-bot" }, label, body), label, thinking, body };
  }

  function addTurn(mine, phases = PHASES) {
    const { bot, label, thinking, body } = botMessage(true);
    $("chat-messages").append(mine, bot);
    const phrase = (text) => thinking.replaceChildren(el("span", { className: "phrase", textContent: text }));
    for (const [after, text] of phases) timers.push(setTimeout(() => phrase(text), after));
    live.textContent = "Working on it.";
    toEnd(bot);
    return { mine, bot, label, thinking, body };
  }

  function finish(turn) {
    stopTimers();
    turn.label.classList.remove("working");
    turn.thinking?.remove();
    turn.thinking = null;
  }

  function failTurn(turn, text) {
    stopTimers();
    turn.mine.remove();
    turn.bot.remove();
    live.textContent = "";
    if (!$("chat-messages").children.length) setMode("home");
    status(text, "error");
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

  // A result card, the way NDC Assist shows one: a small label, the figure, a badge, the details in two columns,
  // and the buttons that act on it.
  function badge({ tone = "accent", text, mark = "" }) {
    return el("span", { className: `rc-badge ${tone}` }, ...(mark ? [icon(mark, 13)] : []), el("span", { textContent: text }));
  }

  function resultCard({ eyebrow, figure = "", tag = null, fields = [], extra = [], actions = [] }) {
    const head = el("div", { className: "rc-head" },
      el("div", { className: "rc-heading" }, el("p", { className: "rc-eyebrow", textContent: eyebrow }),
        ...(figure ? [el("p", { className: "rc-figure mono", textContent: figure })] : [])));
    const slot = el("span", { className: "rc-tag" });
    if (tag) slot.append(badge(tag));
    head.append(slot);
    const card = el("section", { className: "result-card" }, head);
    if (fields.length) {
      card.append(el("dl", { className: "rc-fields" }, ...fields.map(([name, value, mono]) =>
        el("div", {}, el("dt", { textContent: name }), el("dd", { className: mono ? "mono" : "", textContent: value })))));
    }
    card.append(...extra);
    const row = el("div", { className: "rc-actions" }, ...actions);
    card.append(row);
    const note = el("p", { className: "rc-note" });
    note.setAttribute("role", "status");
    card.append(note);
    return { card, slot, row, note, setTag: (next) => slot.replaceChildren(badge(next)) };
  }

  const button = (text, look, onClick) => {
    const node = el("button", { type: "button", className: `btn ${look}`, textContent: text });
    node.addEventListener("click", onClick);
    return node;
  };

  function working(node, on, text) {
    node.disabled = on;
    node.replaceChildren(...(on ? [el("span", { className: "spinner", ariaHidden: "true" })] : []), text);
  }

  // Answers -------------------------------------------------------------------------------------------------------

  const folded = (title, open, ...children) => {
    const node = el("details", { className: "worked", open }, el("summary", { textContent: title }), ...children);
    if (children[0]?.classList?.contains("a2ui-list")) node.classList.add("bills-fold");
    node.addEventListener("toggle", () => {
      if (!node.open) return;
      requestAnimationFrame(() => {
        const top = node.offsetTop - 12;
        const bottom = node.offsetTop + node.offsetHeight;
        if (top < thread.scrollTop) scrollThread(top);
        else if (bottom > thread.scrollTop + thread.clientHeight) scrollThread(bottom - thread.clientHeight + 12);
      });
    });
    return node;
  };

  function billRow(bill) {
    return el("li", {},
      el("span", { className: "what" }, el("span", { className: "when", textContent: `${day(bill.bill_date)} · ` }), bill.shop),
      el("span", { className: "figure mono", textContent: money(bill.total_cents) }), app.billLink(bill, "See receipt"));
  }

  // An answer arrives as an A2UI surface (app/summarizer/a2ui.py); A2UI.render draws it with this page's look.
  // "See receipt" comes back as an A2UI action, and shows that receipt's original photo.
  function surface(reply, animate) {
    if (!reply.a2ui || !window.A2UI) return null;
    return window.A2UI.render(reply.a2ui, {
      text: (node, value, meta) => { if (meta.role === "answer" && animate) reveal(node, value); else node.textContent = value; },
      fold: folded,
      onAction: ({ action }, node) => {
        if (action.name === "open_bill") app.showPhoto(action.context);
        else if (action.name === "open_page" && action.context.page === "print") printAnswer(node);
        else if (action.name === "open_page") goTo(action.context.page, action.context.month);
        else if (action.name === "flag_action") flagAction(action.context, node);
      },
    });
  }

  // A waiting item handled right in the chat (app/summarizer/visual.py tasks): match the right bill, close it as
  // checked, scan the missing bill, or open Card statements. The same calls as the Card statements page, so both agree.
  const FLAG_GONE = "Already handled. Reconciliation has the latest.";
  const DONE = { choose: "Reconciled. The transaction now has its receipt.", not_copy: "Done. It counts as its own receipt now.",
    resolve: "Cleared. Marked as reviewed.", clear_spike: "Reviewed. It is no longer shown for this month." };
  async function flagAction(act, node) {
    if (act.do === "review") { app.open("reconcile", act.month); return; }
    if (act.do === "bills") { app.open("receipts", act.month); return; }
    if (act.do === "open") {
      app.showPhoto({ bill_id: act.bill_id, person_id: act.person_id, bill_date: act.bill_date, shop: act.shop, total_cents: act.total_cents });
      return;
    }
    if (act.do === "scan") {
      app.uploadFor({ person_id: act.person_id, line_date: act.line_date, amount_cents: act.amount_cents, description: act.description });
      return;
    }
    const item = node?.closest('[data-part="flag"]');
    const row = item?.querySelector('[data-part="flag-actions"]');
    const buttons = row ? [...row.querySelectorAll("button")] : [];
    const label = node?.textContent ?? "";
    buttons.forEach((b) => { b.disabled = true; });
    if (node) working(node, true, label);
    const id = encodeURIComponent(act.flag_id);
    const path = act.do === "clear_spike" ? "/anomalies/spikes/clear"
      : act.do === "not_copy" ? `/anomalies/flags/${id}/not-a-copy`
      : `/reconcile/flags/${id}/${act.do === "choose" ? "choose" : "resolve"}`;
    const sent = act.do === "choose" ? { bill_id: act.bill_id }
      : act.do === "clear_spike" ? { person_id: act.person_id, month: act.month, category: act.description } : null;
    let said;
    let reply = null;
    try {
      reply = await api(path, sent
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(sent) }
        : { method: "POST" });
      said = DONE[act.do] ?? DONE.resolve;
      const paid = act.do === "not_copy" ? reply?.matched_card_lines?.[0] : null;
      if (paid) said += ` It reconciles the transaction of ${money(Math.abs(paid.amount_cents))} on ${day(paid.line_date)}.`;
    } catch (error) {
      // The item is still open: say why beside it, and leave the other choices to pick from.
      const keep = (text, drop = false) => {
        if (drop) node?.closest(".sum-flag-actions > div, .sum-flag-actions > *")?.remove();
        else if (node) working(node, false, label);
        buttons.forEach((b) => { b.disabled = false; });
        const note = el("p", { className: "sum-flag-note", textContent: text });
        note.setAttribute("role", "status");
        item?.querySelector(".sum-flag-note")?.remove();
        item?.append(note);
        live.textContent = text;
      };
      if (error.reason === "bill_not_eligible") {
        keep(act.do === "choose" ? "That receipt already reconciles another transaction. Pick another one."
          : "That receipt reconciles another transaction now. Open it in Reconciliation to sort it out.", act.do === "choose");
        return;
      }
      if (error.status !== 409 && error.status !== 404) { keep("That did not go through. Try again."); return; }
      said = FLAG_GONE;
    }
    const done = el("p", { className: "sum-flag-note done", textContent: said });
    done.setAttribute("role", "status");
    row?.replaceWith(done);
    item?.querySelector(".sum-flag-note:not(.done)")?.remove();
    item?.classList.add("handled");
    live.textContent = said;
    document.dispatchEvent(new CustomEvent("flagchanged", { detail: { person_id: person() } }));
    refreshHome();
  }

  function plainAnswer(reply, animate) {
    const box = el("div", { className: "a2ui-column" });
    const text = el("p", { className: "answer-text" });
    text.classList.toggle("cant-see", !reply.figures.length && !reply.bills.length);
    if (animate) reveal(text, reply.answer); else text.textContent = reply.answer;
    box.append(text);
    if (reply.steps?.length) {
      box.append(folded("How I worked this out", false, el("ol", {}, ...reply.steps.map((step) => el("li", { textContent: step })))));
    }
    if (reply.bills.length) {
      const title = reply.bills.length === 1 ? "The receipt behind this answer" : `The ${reply.bills.length} receipts behind this answer`;
      box.append(folded(title, reply.bills.length <= 3, el("ul", { className: "a2ui-list" }, ...reply.bills.map(billRow))));
    }
    return box;
  }

  // The answer's one figure and the bills behind it go in a card; the words stay above it.
  function answerCard(reply, drawn) {
    if (drawn.querySelector('[data-part="summary"]')) return null;  // the answer brought its own picture
    const fold = drawn.querySelector(".bills-fold");
    const figure = reply.figures?.length === 1 ? reply.figures[0].label : "";
    if (!fold && !figure) return null;
    const count = reply.bills?.length ?? 0;
    const { card } = resultCard({
      eyebrow: figure ? "Amount" : "From recorded receipts", figure,
      tag: count ? { text: count === 1 ? "From 1 receipt" : `From ${count} receipts`, mark: "check" } : null,
      extra: fold ? [fold] : [],
    });
    return card;
  }

  function showAnswer(turn, reply, animate = true) {
    finish(turn);
    const drawn = surface(reply, animate) ?? plainAnswer(reply, animate);
    turn.body.append(drawn);
    const card = answerCard(reply, drawn);
    if (card) turn.body.append(card);
    if (reply.chat_id && !reply.note) turn.body.append(feedbackRow(reply.chat_id, reply.feedback));
    live.textContent = reply.answer;
    if (animate && turn.mine) toStart(turn.mine);
    // "Open the policies page", "take me home", "make a family statement" (app/summarizer/pages.py): done as the
    // answer arrives. A chat opened again shows its links only.
    const go = reply.summary?.go;
    if (animate && go) setTimeout(() => goTo(go, reply.summary.links?.[0]?.month ?? ""), 600);
  }

  // A page, home, the + menu's pickers, or a report: what a link or a "go" in an answer asks for.
  function goTo(page, month = "") {
    if (page === "scan") pickPhoto();
    else if (page === "statement") pickStatement();
    else if (page.startsWith("report:")) openReport(page.slice("report:".length));
    else app.open(page, month);
  }

  // Feedback, the first half of the feedback loop: under each answer a person says whether it helped, why (one tap on
  // a reason) and, if they like, a note. Each tap is kept at once with who gave it (POST /feedback). Using it to
  // improve answers, reconciliation and expense categories is the next step: My helpers shows the loop and says so.
  let reasonsFetch = null;
  const feedbackReasons = () => (reasonsFetch ??= api("/feedback/reasons").catch(() => { reasonsFetch = null; return { up: [], down: [] }; }));
  function feedbackRow(chatId, given) {
    let rating = given?.rating ?? null;
    let picked = new Set(given?.reasons ?? []);
    const said = el("span", { className: "fb-said" });
    said.setAttribute("role", "status");
    const chips = el("div", { className: "fb-reasons" });
    chips.setAttribute("role", "group");
    const note = el("input", { className: "control sm fb-note", maxLength: 500, autocomplete: "off",
      ariaLabel: "Feedback note (optional)", value: given?.note ?? "" });
    const form = el("form", { className: "fb-form", noValidate: true }, note, el("button", { type: "submit", className: "btn outline sm", textContent: "Send" }));
    const more = el("div", { className: "fb-more" }, chips, form,
      el("p", { className: "fb-loop", textContent: "Your feedback is kept and helps improve NDC Assist." }));
    more.hidden = true;
    const thumb = (value, label) => {
      const node = el("button", { type: "button", className: "fb-thumb", title: label, ariaLabel: label }, icon(value, 15));
      node.setAttribute("aria-pressed", String(rating === value));
      node.addEventListener("click", async () => {
        if (rating !== value) await send({ rating: value });
        if (rating === value) open();
      });
      return node;
    };
    const up = thumb("up", "Helpful"), down = thumb("down", "Not helpful");
    // The reasons for this rating as chips that stay pressed; the note box asks the matching question.
    async function open() {
      const all = await feedbackReasons();
      chips.ariaLabel = rating === "up" ? "What was good?" : "What was wrong?";
      chips.replaceChildren(...(all[rating] ?? []).map((reason) => {
        const chip = el("button", { type: "button", className: "fb-reason", textContent: reason.label });
        chip.setAttribute("aria-pressed", String(picked.has(reason.key)));
        chip.addEventListener("click", () => {
          const next = new Set(picked);
          if (next.has(reason.key)) next.delete(reason.key); else next.add(reason.key);
          send({ rating, reasons: [...next] });
        });
        return chip;
      }));
      note.placeholder = rating === "up" ? "Anything to add? (optional)" : "What should it have said? (optional)";
      const opening = more.hidden;
      more.hidden = false;
      // The reasons open under the last answer, often below the fold: bring them into view, once, when they open.
      if (opening) more.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
    async function send(body) {
      try {
        const kept = await api("/feedback", { method: "POST", headers: { "content-type": "application/json" },
          body: JSON.stringify({ chat_id: chatId, ...body }) });
        const changed = kept.rating !== rating;
        rating = kept.rating;
        picked = new Set(kept.reasons);
        up.setAttribute("aria-pressed", String(rating === "up"));
        down.setAttribute("aria-pressed", String(rating === "down"));
        said.textContent = "note" in body ? "Thanks, your note is kept." : "Thanks, kept.";
        if (changed || !more.hidden) await open();
      } catch {
        said.textContent = "Could not send. Try again.";
      }
    }
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (rating) send({ rating, note: note.value.trim() });
    });
    return el("div", { className: "fb" }, el("div", { className: "fb-row" },
      el("span", { className: "fb-ask", textContent: "Was this helpful?" }), up, down, said), more);
  }

  function paintSaved(messages) {
    $("chat-messages").replaceChildren();
    for (const msg of messages) {
      const mine = bubble(msg.question, null, msg.created_at ? new Date(msg.created_at) : null);
      const { bot, label, body } = botMessage(false);
      $("chat-messages").append(mine, bot);
      showAnswer({ mine, bot, label, thinking: null, body }, msg, false);
      // Figures an earlier answer gave are as of then: say so, and offer to ask again. Lists, statements and reports
      // (notes) are drawn as they stand now, so they need no such line.
      if (!msg.note && (msg.figures?.length || msg.summary) && msg.created_at && daysAgo(msg.created_at) >= 1) {
        const at = new Date(msg.created_at);
        body.append(el("p", { className: "as-of" },
          el("span", { textContent: `Figures as of ${dayFormat2.format(at)}, ${timeFormat.format(at)}. ` }),
          button("Ask again", "as-of-again", () => ask(msg.question))));
      }
    }
    scrollThread(thread.scrollHeight, false);
  }

  // Print or save as PDF: only this answer (a family statement), on a page of its own.
  function printAnswer(node) {
    const message = node?.closest(".msg-bot");
    if (!message) { window.print(); return; }
    const copy = el("div", { className: "print-copy" }, el("p", { className: "print-org", textContent: facility }), message.cloneNode(true));
    copy.querySelectorAll("details").forEach((fold) => { fold.open = true; });  // the bills behind it go on paper too
    document.body.append(copy);
    document.body.classList.add("print-one");
    window.addEventListener("afterprint", () => { copy.remove(); document.body.classList.remove("print-one"); }, { once: true });
    window.print();
  }

  async function ask(text) {
    const question = (text ?? $("question").value).trim();
    $("f-question").classList.remove("invalid");
    $("h-question").replaceChildren();
    if (!question) {
      $("f-question").classList.add("invalid");
      $("h-question").insertAdjacentHTML("beforeend", ERROR_ICON);
      $("h-question").append(el("span", { textContent: "Type a question first." }));
      $("question").focus();
      return;
    }
    if (!person()) return;
    startThread(question.length > 60 ? `${question.slice(0, 59).trimEnd()}…` : question);
    const ticket = ++asking;
    busy(true);
    status("");
    $("question").value = "";
    const turn = addTurn(bubble(question));
    const settled = new Promise((done) => setTimeout(done, still() ? 0 : SETTLE));
    try {
      const reply = await api("/chat", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ question, person_id: person() || null, conversation_id: conversationId || null, month: app.month() }),
      });
      await settled;
      if (ticket !== asking) return;
      conversationId = reply.conversation_id;
      showAnswer(turn, reply);
      refreshList();
    } catch (error) {
      if (ticket !== asking) return;
      failTurn(turn, say(error));
      $("question").value = question;
    } finally {
      if (ticket === asking) {
        busy(false);
        if (visible() && !touch()) $("question").focus({ preventScroll: true });
      }
    }
  }

  // Chats (titled by their first question), in the side list as in a chat app: newest first, grouped by day, the open
  // one marked. Each reopens where it stopped (every answer, bill and step), and the next question goes on in it.
  const dayFormat2 = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });
  const daysAgo = (iso) => Math.round((new Date(new Date().toDateString()) - new Date(new Date(iso).toDateString())) / 864e5);
  function group(iso) {
    const days = daysAgo(iso);
    return Number.isNaN(days) ? "Earlier" : days <= 0 ? "Today" : days === 1 ? "Yesterday" : days < 7 ? "Previous 7 days" : "Earlier";
  }
  function when(iso) {
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "";
    return daysAgo(iso) <= 1 ? timeFormat.format(at) : dayFormat2.format(at);
  }
  function chatRow(row) {
    const turns = row.turns ?? 0;
    const item = el("button", { type: "button", className: "side-row", title: row.last ? `${row.title}
${row.last}` : row.title },
      el("span", { className: "side-row-title", textContent: row.title }),
      el("span", { className: "side-row-meta", textContent: [when(row.updated_at), `${turns} ${turns === 1 ? "question" : "questions"}`].filter(Boolean).join(" · ") }));
    item.dataset.id = row.conversation_id;
    item.addEventListener("click", () => { side.close(); openConversation(row.conversation_id, row.title); });
    const remove = el("button", { type: "button", className: "side-delete", title: "Delete chat",
      ariaLabel: `Delete chat: ${row.title}` }, icon("trash", 15));
    const wrap = el("div", { className: "side-item" }, item, remove);
    remove.addEventListener("click", () => confirmDelete(wrap, row));
    return wrap;
  }

  // Delete a chat: asked once in place (the row turns into the question), then gone for good, with its answers and
  // their feedback. The receipts and transactions it showed stay. An open chat that is deleted goes back to Home.
  function confirmDelete(wrap, row) {
    const before = [...wrap.childNodes];
    const said = el("p", { className: "side-confirm-text", textContent: "Delete this chat? This can't be undone." });
    const keep = button("Cancel", "ghost sm", () => { wrap.classList.remove("confirming"); wrap.replaceChildren(...before); before[1].focus(); });
    const yes = button("Delete", "danger sm", async () => {
      working(yes, true, "Delete");
      keep.disabled = true;
      try {
        await api(`/chats/${encodeURIComponent(row.conversation_id)}`, { method: "DELETE" });
        if (conversationId === row.conversation_id) goHome();
        status("Chat deleted.");
        refreshList();
      } catch (error) {
        said.textContent = error.status === 404 ? "This chat is already gone." : "Could not delete. Try again.";
        working(yes, false, "Delete");
        keep.disabled = false;
        if (error.status === 404) refreshList();
      }
    });
    wrap.classList.add("confirming");
    wrap.replaceChildren(said, el("div", { className: "side-confirm-actions" }, keep, yes));
    keep.focus();
  }
  // The open chat is marked in the list (and said to screen readers).
  function markOpen() {
    for (const row of $("chat-list").querySelectorAll(".side-row")) {
      if (mode === "thread" && conversationId && row.dataset.id === conversationId) row.setAttribute("aria-current", "true");
      else row.removeAttribute("aria-current");
    }
  }
  async function refreshList() {
    const who = person();
    $("side-who").textContent = who && personName() ? `${personName()}'s chats` : "Chats";
    if (!who) { $("chat-list").replaceChildren(); return; }
    try {
      const rows = await api(`/chats?person_id=${encodeURIComponent(who)}`);
      if (who !== person()) return;
      if (!rows.length) {
        $("chat-list").replaceChildren(el("p", { className: "side-empty", textContent: "No chats yet. Ask a question to start one." }));
        return;
      }
      const parts = [];
      let last = null;
      for (const row of rows) {
        const name = group(row.updated_at);
        if (name !== last) parts.push(el("p", { className: "side-group", textContent: name }));
        last = name;
        parts.push(chatRow(row));
      }
      $("chat-list").replaceChildren(...parts);
      markOpen();
    } catch {
      $("chat-list").replaceChildren(el("p", { className: "side-empty", textContent: "Chats could not be loaded. Try again shortly." }));
    }
  }

  async function openConversation(id, title = "") {
    const ticket = ++asking;
    stopTimers();
    busy(true);
    status("");
    try {
      const found = await api(`/chats/${encodeURIComponent(id)}`);
      if (ticket !== asking) return;
      setMode("thread", title || found.title || "Ask about spending");
      conversationId = found.conversation_id;
      paintSaved(found.messages || []);  // ends at the last answer; the next question continues this chat
      markOpen();
    } catch (error) {
      if (ticket === asking) status(say(error), "error");
    } finally {
      if (ticket === asking) {
        busy(false);
        if (visible() && !touch()) $("question").focus({ preventScroll: true });
      }
    }
  }

  function examples() {
    const name = personName();
    const month = monthName(app.month());  // the month on screen, as the home card shows it
    const list = name ? [`What were ${name}'s total expenses in ${month}?`, `How much is left in ${name}'s funds?`,
      `Did we buy ${name} anything for pain?`, `Can the fund pay for gift cards?`] : [];
    $("ask-examples").replaceChildren(...list.map((text) => {
      const item = el("button", { type: "button", className: "home-chip", textContent: text });
      item.addEventListener("click", () => ask(text));
      return item;
    }));
  }

  // Bills: + reads a photo into a card. Save keeps it as read; Edit opens every field on Receipts first. -------------

  // A card payment with no bill yet that this bill pays: same amount, 0 to 5 days after the bill's date, the same
  // days the server matches in (MATCH_DAYS in app/reconcile/matching.py), so a card never says "Matched" for a bill
  // that saving would not match.
  const MATCH_DAYS = 5;
  function cardMatch(draft, space) {
    if (draft.total_cents == null || !draft.bill_date || !space?.flags) return null;
    const billDay = utc(draft.bill_date).getTime();
    return space.flags.find((flag) => {
      if (flag.kind !== "missing_receipt" || flag.amount_cents == null || !flag.line_date) return false;
      const after = (utc(flag.line_date).getTime() - billDay) / 864e5;
      return Math.abs(flag.amount_cents) === draft.total_cents && after >= 0 && after <= MATCH_DAYS;
    }) ?? null;
  }

  function readSummary(draft, match) {
    const items = draft.items?.length ?? 0;
    const shop = draft.shop ? `a ${draft.shop} receipt` : "a receipt";
    const when = draft.bill_date ? ` from ${day(draft.bill_date)}` : "";
    const total = draft.total_cents == null ? "" : ` for ${money(draft.total_cents)}`;
    if (match) {
      const what = draft.shop ? `this ${draft.shop} receipt` : "this receipt";
      return `This reconciles ${what} with ${personName()}'s transaction of ${money(Math.abs(match.amount_cents))} on ${day(match.line_date)}. Check the details below before you save it.`;
    }
    return [`I read ${shop}${when}${total}, with ${items} ${items === 1 ? "item" : "items"}.`,
      toCheck(draft) ? "Check the details below, then save it." : "Check the details below before you save it.",
    ].filter(Boolean).join(" ");
  }

  // What a person must look at before this bill can be saved (app/web/cards.js): a shop, date, total or tax not read
  // clearly (those need Edit, beside the photo), and items whose category is a guess (picked right on the card).
  const { unsureItems } = window.ndcCards;
  const toCheck = (draft) => window.ndcCards.unsureFields(draft) + unsureItems(draft).length;
  let categories = null;
  const loadCategories = () => (categories ??= api("/receipts/categories").catch(() => { categories = null; return []; }));
  const label = (c) => c[0].toUpperCase() + c.slice(1);

  // A card in the chat is an A2UI surface (app/web/cards.js builds it, app/web/a2ui.js draws it, as for every answer).
  // A badge's icon is the one thing this page adds; the card's buttons come back as A2UI actions.
  function drawCard(message, onAction) {
    const card = window.A2UI.render(message, {
      text: (node, value, meta) => {
        if (meta.style === "badge" && ICON[meta.mark]) node.replaceChildren(icon(meta.mark, 13), el("span", { textContent: value }));
        else node.textContent = value;
      },
      onAction: ({ action }) => onAction(action),
    });
    const tag = card.querySelector('[data-part="tag"]');
    return {
      card, row: card.querySelector('[data-part="actions"]'), note: card.querySelector('[data-part="note"]'),
      data: card.a2uiData,
      setTag: ({ tone = "accent", text, mark = "" }) => {
        tag.className = `rc-badge ${tone}`;
        tag.replaceChildren(...(mark ? [icon(mark, 13)] : []), el("span", { textContent: text }));
      },
    };
  }

  function scanCard(draft, file, who, list, match) {
    const edit = () => app.checkDraft({ person_id: who, draft: withPicks(draft, parts), file });
    const parts = drawCard(window.ndcCards.bill(draft, { resident: personName(), match, categories: list }), (action) => {
      if (action.name === "save_bill") saveBill(draft, who, parts, action.context.picks ?? []);
      else if (action.name === "edit_bill") edit();
    });
    return parts;
  }

  // A card changed by typed words is kept, greyed, above the new one, so the chat still shows what was read.
  function retire(parts) {
    parts.card.querySelector('[data-part="picks"]')?.remove();
    parts.row.replaceChildren();
    parts.note.textContent = "";
    parts.setTag({ tone: "muted", text: "Changed below" });
    parts.card.classList.add("retired");
  }

  // Categories a person picked on a card carry over when the card is changed; a guess left as it was stays to review.
  const pickedOnCard = (parts, draft) => window.billChanges.picked(parts.data.picks, draft);
  // The draft with the categories picked on its card, for Edit (Receipts opens it with those picks in place).
  const withPicks = (draft, parts) => (parts ? window.billChanges.apply(draft, { items: pickedOnCard(parts, draft) }) : draft);

  function changeSaid(result, draft) {
    const said = result.fields.map(({ field, value }) => ({
      total_cents: `the total to ${money(value)}`, tax_cents: `the tax to ${money(value)}`,
      bill_date: `the date to ${day(value)}`, shop: `the merchant to ${value}`,
    })[field]);
    const byCategory = new Map();
    for (const { index, category } of result.items) byCategory.set(category, [...(byCategory.get(category) ?? []), index]);
    for (const [category, indexes] of byCategory) {
      const what = indexes.length === draft.items.length && indexes.length > 1 ? `all ${indexes.length} items`
        : indexes.length === 1 ? draft.items[indexes[0]].description ?? "the item" : `${indexes.length} items`;
      said.push(`${what} to ${label(category)}`);
    }
    return said.length > 1 ? `${said.slice(0, -1).join(", ")} and ${said.at(-1)}` : said[0];
  }

  // "Ask to change an amount or a category": words typed while a bill card waits change that card (app/web/changes.js).
  // Returns false when the words are not a change, so they go to the questions instead.
  function changeBill(text) {
    const reader = window.billChanges;
    const now = pendingDraft;
    if (!reader || !text) return false;
    const result = reader.parse(text, now.draft, now.list ?? []);
    const found = result.fields.length + result.items.length;
    if (!found && !result.unclear && !reader.asksForChange(text)) return false;
    $("question").value = "";
    status("");
    const mine = bubble(text);
    const { bot, body } = botMessage(false);
    $("chat-messages").append(mine, bot);
    const answer = el("p", { className: "answer-text" });
    body.append(answer);
    if (!found) {
      const example = unsureItems(now.draft)[0]?.description ?? now.draft.items?.[0]?.description ?? "Snack mix";
      const help = result.unclear ?? `I can change the total, tax, date or merchant, or an item's expense category. For example: "change the date to Nov 15" or "${example} is groceries".`;
      reveal(answer, help);
      live.textContent = help;
      toStart(mine);
      return true;
    }
    const draft = reader.apply(reader.apply(now.draft, { items: pickedOnCard(now.parts, now.draft) }), result);
    retire(now.parts);
    const match = draft.possible_duplicate_of?.length ? null : cardMatch(draft, now.space);
    const ready = toCheck(draft) ? "Check the card, then save it." : "Check the card before you save it.";
    const said = `Done. I changed ${changeSaid(result, draft)}.${match ? ` It now reconciles ${personName()}'s transaction of ${money(Math.abs(match.amount_cents))} on ${day(match.line_date)}.` : ""} ${ready}`;
    reveal(answer, said);
    const parts = scanCard(draft, now.file, now.person_id, now.list ?? [], match);
    body.append(parts.card);
    pendingDraft = { ...now, draft, parts };
    live.textContent = said;
    toStart(mine);
    header();
    return true;
  }

  // "Ready to save" on home opens the bill's card again in a chat.
  function reopenDraft(ready) {
    startThread("Add a receipt");
    const { bot, body } = botMessage(false);
    const what = ready.draft.shop ? `This ${ready.draft.shop} receipt` : "This receipt";
    const answer = el("p", { className: "answer-text", textContent: `${what} is ready to save. Check the details below, then save it.` });
    const draft = withPicks(ready.draft, ready.parts);  // categories already picked on the card stay picked
    const match = draft.possible_duplicate_of?.length ? null : cardMatch(draft, ready.space);
    const parts = scanCard(draft, ready.file, ready.person_id, ready.list ?? [], match);
    body.append(answer, parts.card);
    $("chat-messages").append(bot);
    pendingDraft = { ...ready, draft, parts };
    header();
    toStart(bot);
  }

  async function saveBill(draft, who, parts, picks) {
    if (who !== person()) { parts.note.textContent = `Pick ${draft.shop ?? "this receipt"}'s resident again to save it.`; return; }
    const chosen = new Map(picks.filter((p) => p.category?.length).map((p) => [p.index, p.category[0]]));
    const selects = [...parts.card.querySelectorAll('[data-part="picks"] select')];
    const empty = picks.map((p, n) => (p.category?.length ? null : selects[n])).filter(Boolean);
    selects.forEach((s) => s.classList.toggle("invalid", empty.includes(s)));
    if (empty.length) {
      parts.note.textContent = empty.length === 1 ? "Pick a category for the item above." : `Pick a category for ${empty.length} items.`;
      empty[0].focus();
      return;
    }
    // A receipt that may not be in US dollars: the first tap says so, the second records its amounts as dollars.
    const foreign = (draft.needs_check ?? []).includes("currency");
    if (foreign && !parts.currencyChecked) {
      parts.currencyChecked = true;
      parts.note.textContent = "This receipt may not be in US dollars. Its amounts are recorded as dollars: check them against the photo, then tap Save again.";
      return;
    }
    const save = parts.row.querySelector(".btn.primary");
    working(save, true, "Saving…");
    parts.note.textContent = "";
    try {
      const saved = await api(`/receipts/${draft.draft_id}/save`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({
          shop: draft.shop, bill_date: draft.bill_date, total_cents: draft.total_cents, tax_cents: draft.tax_cents ?? null,
          items: draft.items.map((item, n) => ({ description: item.description, quantity: item.quantity, total_cents: item.total_cents,
            category: chosen.get(n) || item.category })),
          ...(foreign ? { currency_confirmed: true } : {}),
        }),
      });
      if (pendingDraft?.draft.draft_id === draft.draft_id) pendingDraft = null;
      header();
      parts.card.querySelector('[data-part="picks"]')?.remove();
      parts.setTag(saved.flags?.length ? { tone: "warning", text: "Saved, check it" } : { tone: "positive", text: "Saved", mark: "check" });
      parts.row.replaceChildren(app.billLink({ bill_id: saved.id, person_id: who, bill_date: saved.bill_date }, "See receipt"));
      // Who approved it, and when: the card keeps the record in the chat.
      const by = app.caretaker()?.caretaker;
      parts.row.prepend(el("p", { className: "rc-audit", textContent: `${by ? `Saved by ${by}` : "Saved"} · ${timeFormat.format(new Date())}` }));
      const matched = saved.matched_card_lines ?? [];
      const text = saved.flags?.length ? `Saved. ${saved.flags[0].detail}`
        : matched.length ? `Saved. It reconciles the transaction of ${money(Math.abs(matched[0].amount_cents))} on ${day(matched[0].line_date)}.`
          : `Saved to ${personName()}'s receipts.`;
      const line = el("p", { className: "answer-text follow" });
      reveal(line, text);
      parts.card.after(line);
      toEnd(line);
      live.textContent = text;
      document.dispatchEvent(new CustomEvent("billsaved", { detail: { ...saved, person_id: who, draft_id: draft.draft_id, from: "assist" } }));
      const kept = notes.get(draft.draft_id);
      if (kept) {
        notes.delete(draft.draft_id);
        const shop = saved.shop || draft.shop || "The receipt";
        keepNote({ kind: "scan", person_id: who, chat_id: kept.chat_id, question: kept.question, bill_ids: [saved.id],
          answer: `Saved ${shop}, ${money(saved.total_cents ?? draft.total_cents ?? 0)}, to ${personName()}'s receipts. ${text.startsWith("Saved. ") ? text.slice(7) : ""}`.trim() });
      }
      refreshHome();
    } catch (error) {
      working(save, false, "Save receipt");
      parts.note.textContent = app.receiptMessage ? app.receiptMessage(error) : "The receipt was not saved. Try again.";
    }
  }

  async function scanPhoto(file, text, thumb = URL.createObjectURL(file)) {
    const who = person();
    if (!file || !who) return;
    startThread("Add a receipt", true);
    pendingDraft = null;
    const ticket = ++asking;
    busy(true);
    status("");
    const turn = addTurn(bubble(text, { kind: "photo", name: file.name, thumb }), SCAN_PHASES);
    const settled = new Promise((done) => setTimeout(done, still() ? 0 : SETTLE));
    const form = new FormData();
    form.append("photo", file);
    form.append("person_id", who);
    try {
      const draft = await api("/receipts/scan", { method: "POST", body: form });
      const [list, space] = await Promise.all([loadCategories(), draft.bill_date
        ? api(`/reconcile/workspace?${new URLSearchParams({ person_id: who, month: draft.bill_date.slice(0, 7) })}`).catch(() => null) : null]);
      await settled;
      if (ticket !== asking) return;
      finish(turn);
      const match = draft.possible_duplicate_of?.length ? null : cardMatch(draft, space);
      const summary = readSummary(draft, match);
      const answer = el("p", { className: "answer-text" });
      reveal(answer, summary);
      const parts = scanCard(draft, file, who, list, match);
      turn.body.append(answer, parts.card);
      pendingDraft = { person_id: who, draft, file, list, space, parts };
      header();
      live.textContent = summary;
      toStart(turn.mine);
      const total = draft.total_cents != null ? ` · ${money(draft.total_cents)}` : "";
      keepNote({ kind: "scan", person_id: who, question: text, title: `${draft.shop || "A"} receipt${total}`, answer: summary }, ticket)
        .then((kept) => { if (kept && draft.draft_id) notes.set(draft.draft_id, { chat_id: kept.chat_id, question: text }); });
    } catch (error) {
      if (ticket !== asking) return;
      URL.revokeObjectURL(thumb);
      failTurn(turn, app.receiptMessage ? app.receiptMessage(error) : "The receipt reader did not answer. Try again.");
    } finally {
      if (ticket === asking) busy(false);
    }
  }

  // Card statements: a CSV of card payments is matched to saved bills; the card says what still needs a look. -----

  async function importStatement(file, text) {
    const who = person();
    if (!file || !who) return;
    const month = app.month();
    startThread("Reconciliation", true);
    const ticket = ++asking;
    busy(true);
    status("");
    const turn = addTurn(bubble(text, { kind: "card", name: file.name }), STATEMENT_PHASES);
    const settled = new Promise((done) => setTimeout(done, still() ? 0 : SETTLE));
    const form = new FormData();
    form.append("person_id", who);
    form.append("month", month);
    form.append("file", file);
    try {
      const result = await api("/reconcile/statements", { method: "POST", body: form });
      const space = await api(`/reconcile/workspace?${new URLSearchParams({ person_id: who, month })}`).catch(() => null);
      await settled;
      if (ticket !== asking) return;
      finish(turn);
      const summary = window.ndcCards.statementSummary(result, space);
      const answer = el("p", { className: "answer-text" });
      reveal(answer, summary);
      const parts = drawCard(window.ndcCards.statement(result, space, { resident: personName(), month }), (action) => {
        if (action.name === "open_page") app.open(action.context.page, month);
        else if (action.name === "ask") ask(`Summarize reconciliation for ${monthName(action.context.month || month)}.`);
      });
      turn.body.append(answer, parts.card);
      live.textContent = summary;
      toStart(turn.mine);
      document.dispatchEvent(new CustomEvent("statementimported", { detail: { person_id: who, month } }));
      keepNote({ kind: "statement", person_id: who, month, question: text, title: `Reconciliation · ${monthName(month)}`,
        answer: summary }, ticket);
      refreshHome();
    } catch (error) {
      if (ticket !== asking) return;
      failTurn(turn, app.statementMessage ? app.statementMessage(error) : "The transactions were not imported. Try again.");
    } finally {
      if (ticket === asking) busy(false);
    }
  }

  // Home: the money card and what is waiting -----------------------------------------------------------------------

  function moneyRow(label, cents, of, tone) {
    const fill = el("span", { className: `money-fill ${tone}` });
    fill.style.width = `${of > 0 ? Math.max(0, Math.min(100, (cents / of) * 100)) : 0}%`;
    return el("div", { className: "money-row" },
      el("div", { className: "money-line" }, el("span", { textContent: label }), el("span", { className: "mono", textContent: money(cents) })),
      el("span", { className: "money-track" }, fill));
  }

  // The Anomaly Detector in the money card: one bar in two colours (saved bill, anomaly: nothing goes into the books without a bill, so a payment with none is an anomaly too) and a key
  // that says what each colour holds. GET /anomalies puts every payment in exactly one group, so the parts add up.
  const DETECTOR = { saved: "good", anomaly: "warn" };

  function detector(found) {
    const unit = found.over === "card" ? ["transaction", "transactions"] : ["receipt", "receipts"];
    const shown = found.groups.filter((g) => g.count);
    const bar = el("div", { className: "detector-bar", role: "img",
      ariaLabel: shown.map((g) => `${g.label}: ${money(g.cents)}`).join(", ") || "Nothing this month" },
      ...shown.map((g) => {
        const part = el("span", { className: `detector-part ${DETECTOR[g.key]}` });
        part.style.flexGrow = String(Math.max(g.cents, 1));
        return part;
      }));
    const rows = found.groups.map((g) => {
      const row = el("button", { type: "button", className: "detector-row" },
        el("span", { className: `detector-swatch ${DETECTOR[g.key]}`, ariaHidden: "true" }),
        el("span", { className: "detector-name", textContent: g.label }),
        el("span", { className: "detector-count", textContent: `${g.count} ${g.count === 1 ? unit[0] : unit[1]}` }),
        el("span", { className: "detector-amount mono", textContent: money(g.cents) }));
      row.addEventListener("click", () => (g.key === "saved" ? app.show("receipts") : reviewAnomalies(g.key)));
      return row;
    });
    // The rows say how many; the heading only says when nothing waits at all.
    const spikes = found.spikes ?? [];
    const waiting = found.groups.some((g) => g.key !== "saved" && g.open) || found.other_bills > 0 || spikes.length > 0;
    const section = el("div", { className: "detector" },
      el("div", { className: "detector-head" },
        el("p", { className: "detector-title", textContent: "Anomaly Detector" }),
        ...(waiting ? [] : [el("span", { className: "detector-state good", textContent: "All clear" })])),
      bar, el("div", { className: "detector-rows" }, ...rows));
    if (found.other_bills) {
      const more = el("button", { type: "button", className: "detector-more",
        textContent: `Also ${found.other_bills} recorded ${found.other_bills === 1 ? "receipt is an exception" : "receipts are exceptions"} ›` });
      more.addEventListener("click", () => reviewAnomalies("anomaly"));
      section.append(more);
    }
    // A category that cost far more than in a usual month (app/anomalies.py spikes): one line, the biggest named.
    if (spikes.length) {
      const top = spikes[0];
      const rest = spikes.length > 1 ? ` and ${spikes.length - 1} more` : "";
      const up = el("button", { type: "button", className: "detector-more",
        textContent: `Spending variance: ${top.label}, ${money(top.cents)} (usually ${money(top.usual_cents)})${rest} ›` });
      up.addEventListener("click", () => reviewAnomalies("anomaly"));
      section.append(up);
    }
    return section;
  }

  // Reviewing by hand: what waits for the month opens in a chat of its own, each item with Open bill / Review and the
  // ways to clear it (GET /anomalies/review; the buttons are the flag actions above). No model is asked.
  const REVIEW_TITLE = { all: "Exceptions", anomaly: "Exceptions", no_bill: "Missing receipts" };
  const REVIEW_ASK = { all: "the exceptions", anomaly: "the exceptions", no_bill: "transactions with a missing receipt" };
  function reviewAnomalies(show) {
    const month = app.month();
    builtAnswer({ title: `${REVIEW_TITLE[show]} · ${monthName(month)}`, question: `Show ${REVIEW_ASK[show]} for ${monthName(month)}.`,
      url: "/anomalies/review", query: { month, show }, note: { kind: "review", month, show },
      failed: "Could not open that list right now. Try again shortly." });
  }

  // Reports from the + menu (app/reports.py): built by code from the saved bills, kept as a chat that shows them as
  // they stand when reopened. The family statement prints on its own (Print or save as PDF).
  const REPORTS = {
    family: { url: "/reports/family-statement", title: "Resident expense statement",
      ask: (name, month) => `Make ${name}'s expense statement for ${monthName(month)}.` },
    trend: { url: "/reports/trend", title: "Expenses over 6 months",
      ask: (name, month) => `Show ${name}'s expenses over the six months to ${monthName(month)}.` },
  };
  function openReport(kind) {
    const month = app.month();
    const report = REPORTS[kind];
    builtAnswer({ title: `${report.title} · ${monthName(month)}`, question: report.ask(personName() || "this resident", month),
      url: report.url, query: { month }, note: { kind, month }, failed: "Could not make that report right now. Try again shortly." });
  }

  // An answer the app builds by code (no model), in a chat of its own: the question as if typed, the answer card, and
  // the chat kept in the side list.
  async function builtAnswer({ title, question, url, query, note, failed }) {
    const who = person();
    if (!who) return;
    startThread(title, true);
    const ticket = ++asking;
    const mine = bubble(question);
    const { bot, label, thinking, body } = botMessage(true);
    $("chat-messages").append(mine, bot);
    const turn = { mine, bot, label, thinking, body };
    try {
      const reply = await api(`${url}?${new URLSearchParams({ person_id: who, ...query })}`);
      if (ticket !== asking || who !== person()) return;
      showAnswer(turn, reply, false);
      scrollThread(0, false);
      keepNote({ ...note, person_id: who, question, title, answer: reply.answer }, ticket);
    } catch {
      if (ticket !== asking) return;
      stopTimers();
      goHome();
      status(failed, "error");
    }
  }

  function taskCard({ tone, mark, figure, title, note, onClick }) {
    const card = el("button", { type: "button", className: `task-card ${tone}` },
      el("span", { className: "task-top" }, icon(mark, 18), el("span", { className: "task-dot", ariaHidden: "true" })),
      el("span", { className: "task-figure mono", textContent: figure }),
      el("span", { className: "task-title", textContent: title }),
      el("span", { className: "task-note", textContent: note }));
    card.addEventListener("click", onClick);
    return card;
  }

  async function refreshHome() {
    const who = person();
    if (!who) return;
    const ticket = ++homeTicket;
    const month = app.month();
    const [bills, space, found, funds] = await Promise.all([
      api(`/bills?${new URLSearchParams({ person_id: who, month })}`).catch(() => null),
      api(`/reconcile/workspace?${new URLSearchParams({ person_id: who, month })}`).catch(() => null),
      api(`/anomalies?${new URLSearchParams({ person_id: who, month })}`).catch(() => null),
      api(`/balance?${new URLSearchParams({ person_id: who })}`).catch(() => null),
    ]);
    if (ticket !== homeTicket || who !== person()) return;
    // What is left in the resident's funds: the opening balance and the transactions imported since.
    $("money-balance").hidden = !funds;
    if (funds) {
      // Tapping it asks how it is worked out: the opening balance, money in and the transactions since.
      const line = el("button", { type: "button", className: "money-balance-link",
        title: "How is this worked out?" }, el("span", { textContent: "Funds balance " }),
        el("strong", { className: "mono", textContent: money(funds.balance_cents) }),
        el("span", { textContent: ` as of ${day(funds.as_of)} ›` }));
      line.addEventListener("click", () => ask(`How much is left in ${personName()}'s funds?`));
      $("money-balance").replaceChildren(line);
    }
    $("money-label").textContent = `${space?.lines ? "Card transactions" : "Expenses"} · ${monthName(month)}`;
    const chip = $("money-chip");
    if (!bills && !space) {
      $("money-figure").textContent = "–";
      $("money-caption").textContent = "Could not load right now. Try again shortly.";
      $("money-rows").replaceChildren();
      chip.hidden = true;
      $("task-cards").replaceChildren();
      return;
    }
    const counted = (bills ?? []).filter((b) => !b.duplicate_of);  // a copy is never counted twice
    const billsTotal = counted.reduce((sum, b) => sum + b.total_cents, 0);
    const flagged = (bills ?? []).filter((b) => b.open_flags.length).length;  // as Receipts counts "To check"
    if (space?.lines) {
      $("money-figure").textContent = money(space.card_cents);
      $("money-caption").textContent = "Paid from resident funds";
      chip.textContent = `${space.reconciled ?? space.matched}/${space.lines} reconciled`;
      chip.hidden = false;
      $("money-rows").replaceChildren(...(found?.over === "card" ? [detector(found)] : [
        moneyRow("Reconciled", space.reconciled_cents ?? space.matched_cents, space.card_cents, "good"),
        moneyRow("Exception", space.card_cents - (space.reconciled_cents ?? space.matched_cents), space.card_cents, "warn")]));
    } else {
      $("money-figure").textContent = money(billsTotal);
      $("money-caption").textContent = `From ${counted.length} ${counted.length === 1 ? "receipt" : "receipts"}`;
      chip.hidden = true;
      $("money-rows").replaceChildren(...(found?.over === "bills" && found.count ? [detector(found)]
        : [moneyRow("Expenses", billsTotal, billsTotal, "bad")]),
        el("p", { className: "money-hint", textContent: "Reconcile the card transactions to see which have a receipt." }));
    }
    const ready = pendingDraft?.person_id === who ? pendingDraft : null;
    const first = ready
      ? taskCard({ tone: "indigo", mark: "photo", figure: ready.draft.total_cents == null ? "Receipt" : money(ready.draft.total_cents),
        title: `${ready.draft.shop ?? "A"} receipt`, note: "Ready to save", onClick: () => reopenDraft(ready) })
      : taskCard({ tone: "indigo", mark: "bill", figure: `${counted.length} ${counted.length === 1 ? "receipt" : "receipts"}`,
        title: "Receipts this month", note: flagged ? `${flagged} ${flagged === 1 ? "exception" : "exceptions"}` : "No exceptions", onClick: () => app.show("receipts") });
    // Card payments to check, counted as the Anomaly Detector colours them (orange + red), so the card and the bar agree.
    const toCheck = found?.over === "card"
      ? found.groups.filter((g) => g.key !== "saved").reduce((sum, g) => sum + (g.open ?? g.count), 0) : null;
    const open = toCheck ?? space?.flags.length ?? 0;
    const second = space?.lines
      ? taskCard({ tone: "amber", mark: "flag", figure: `${open} ${open === 1 ? "exception" : "exceptions"}`, title: "Transactions",
        note: open ? "Review in Reconciliation" : "All reconciled",
        onClick: () => (toCheck == null ? app.show("reconcile") : reviewAnomalies("all")) })
      : taskCard({ tone: "amber", mark: "card", figure: "Not reconciled", title: "Transactions",
        note: "Reconcile transactions", onClick: pickStatement });
    $("task-cards").replaceChildren(first, second);
  }

  // Helpers: the Business Office Helper and what it can do right now ------------------------------------------------

  // The feedback loop, as three steps a person can see: the first two are on (what they rated is counted here), the
  // third, using it to improve the system, is the next piece of work and says so.
  function feedbackLoop(loop) {
    const rated = loop?.given ?? 0;
    const steps = [
      ["You rate an answer", rated ? `${rated} rated so far: ${loop.helpful} helpful, ${loop.not_helpful} not helpful`
        : "Helpful or not under every answer, a reason in one tap, and a note if you like", true],
      ["It is kept with who gave it and why", "Tied to the answer and the resident, so a pattern can be seen", true],
      ["It improves reconciliation, expense categories and answers", "What people mark wrong is reviewed and put right at the source", false],
    ];
    return el("article", { className: "helper-card" },
      el("div", { className: "helper-head" }, el("span", { className: "helper-icon" }, icon("learn", 18)),
        el("div", { className: "helper-name" }, el("p", { className: "helper-title", textContent: "Feedback loop" }),
          el("p", { className: "helper-sub", textContent: "Your feedback helps improve NDC Assist" })),
        el("span", { className: "helper-state on", textContent: "Collecting" })),
      el("ol", { className: "helper-skills loop-steps" }, ...steps.map(([name, what, on], index) =>
        el("li", {}, el("span", { className: "loop-number", textContent: String(index + 1), ariaHidden: "true" }),
          el("span", { className: "skill-text" }, el("span", { className: "skill-name", textContent: name }),
            el("span", { className: "skill-what", textContent: what })),
          el("span", { className: `helper-state ${on ? "on" : "later"}`, textContent: on ? "On" : "Coming soon" })))));
  }

  async function showHelpers() {
    setMode("helpers", "Care helpers");
    const view = $("helpers-view");
    view.replaceChildren(el("p", { className: "secondary", textContent: "Checking your helpers…" }));
    const [health, loop] = await Promise.all([api("/health").catch(() => null), api("/feedback/summary").catch(() => null)]);
    if (mode !== "helpers") return;
    const state = (on) => el("span", { className: `helper-state ${on ? "on" : "off"}`, textContent: on ? "On" : "Off" });
    const skills = [
      ["Read receipts", "Merchant, date, total and each line item, sorted into expense categories", Boolean(health)],
      ["Reconcile transactions", "Every transaction reconciled with a receipt (CSV now, bank link through Plaid soon)", Boolean(health)],
      ["Answer questions", "Figures from recorded receipts, with the receipts behind them", Boolean(health) && health.model !== "off"],
      ["Resident expense statements", "A month's expenses by category, ready to print or save as PDF", Boolean(health)],
      ["Expenses over time", "Six months side by side, and what moved", Boolean(health)],
      ["Linked transactions", "Which transaction paid for which receipt", Boolean(health) && Boolean(health.graph) && health.graph !== "off"],
      ["Search by meaning", "Finds an item when your words differ from the receipt, then follows it to its transaction", Boolean(health) && health.search === "on"],
      ["Funds balance", "The opening balance, money in and the transactions since", Boolean(health)],
    ];
    const main = el("article", { className: "helper-card main" },
      el("div", { className: "helper-head" }, el("span", { className: "helper-icon" }, icon("office", 18)),
        el("div", { className: "helper-name" }, el("p", { className: "helper-title", textContent: "Business Office Helper" }),
          el("p", { className: "helper-sub", textContent: "Default helper" })),
        el("span", { className: "helper-state on dot", textContent: "On" })),
      el("p", { className: "helper-text", textContent: "Reads receipts, reconciles each card transaction with a receipt, and answers questions about resident funds with the receipts behind every figure." }),
      el("ul", { className: "helper-skills" }, ...skills.map(([name, what, on]) =>
        el("li", {}, el("span", { className: "skill-text" }, el("span", { className: "skill-name", textContent: name }),
          el("span", { className: "skill-what", textContent: what })), state(on)))));
    const checks = [
      ["Possible duplicates", "The same receipt recorded twice is never counted twice"],
      ["Unusual amounts", "A first large receipt from a merchant, or one far above what is usual there"],
      ["Missing receipts", "A transaction with no receipt: it cannot go into the books without one"],
      ["Unclear receipts", "A receipt read with low confidence (blurry, torn or faded): a person reviews it against the photo"],
      ["Amount mismatches", "A tip or tax that makes the transaction and its receipt differ a little"],
      ["Spending variances", "An expense category far above a usual month"],
    ];
    const watcher = el("article", { className: "helper-card" },
      el("div", { className: "helper-head" }, el("span", { className: "helper-icon" }, icon("flag", 18)),
        el("div", { className: "helper-name" }, el("p", { className: "helper-title", textContent: "Anomaly Detector" }),
          el("p", { className: "helper-sub", textContent: "Works with the Business Office Helper" })),
        state(Boolean(health))),
      el("p", { className: "helper-text", textContent: "Watches every transaction and receipt and raises an exception for anything off before it reaches the books. The home screen shows each month in two colours: reconciled and exception. A transaction with a missing or unclear receipt stays an exception until a person reviews it." }),
      el("ul", { className: "helper-skills" }, ...checks.map(([name, what]) =>
        el("li", {}, el("span", { className: "skill-text" }, el("span", { className: "skill-name", textContent: name }),
          el("span", { className: "skill-what", textContent: what })), state(Boolean(health))))));
    const later = [["Admissions Helper", "Hospital referrals and welcome forms", "admit"],
      ["Medicaid Helper", "Papers and spend-down tracking", "papers"],
      ["Payee & Guardian Helper", "Monthly benefits, payables and reports", "payee"]];
    view.replaceChildren(
      el("h1", { className: "helpers-title", textContent: "Your helpers" }),
      el("p", { className: "helpers-lead", textContent: "Turn on the helpers that read your papers and get daily tasks ready for you to approve." }),
      main,
      watcher,
      feedbackLoop(loop),
      ...later.map(([name, sub, mark]) => el("article", { className: "helper-card" },
        el("div", { className: "helper-head" }, el("span", { className: "helper-icon plain" }, icon(mark, 18)),
          el("div", { className: "helper-name" }, el("p", { className: "helper-title", textContent: name }),
            el("p", { className: "helper-sub muted", textContent: sub })),
          el("span", { className: "helper-state later", textContent: "Not set up" })))),
      button("Back to Home", "primary lg helpers-home", goHome));
  }

  // Attaching: a photo or statement waits in the box with what to do with it, in words the person can change, and
  // goes when they send it (as in "Add this check to Margaret Vance's account").
  const instruction = (kind) => (kind === "photo" ? `Add this receipt to ${personName()}'s account.`
    : `Reconcile these transactions with ${personName()}'s receipts for ${monthName(app.month())}.`);

  function attach(file, kind) {
    if (!file || !person()) return;
    const before = attached;
    clearAttachment();
    const thumb = kind === "photo" ? URL.createObjectURL(file) : null;
    attached = { kind, file, thumb };
    const remove = el("button", { type: "button", className: "attach-remove", ariaLabel: `Remove ${file.name}`, textContent: "×" });
    remove.addEventListener("click", () => { clearAttachment(true); $("question").focus(); });
    const chip = el("div", { className: "attach-chip" },
      thumb ? el("img", { src: thumb, alt: "" }) : icon("card", 16),
      el("span", { className: "attach-name mono", textContent: file.name }), remove);
    $("attach").replaceChildren(chip);
    $("attach").hidden = false;
    const box = $("question");
    if (!box.value.trim() || box.value === (before && instruction(before.kind))) box.value = instruction(kind);
    status("");
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  }

  function clearAttachment(revoke = false) {
    const box = $("question");
    if (attached && box.value === instruction(attached.kind)) box.value = "";
    if (revoke && attached?.thumb) URL.revokeObjectURL(attached.thumb);
    attached = null;
    $("attach").replaceChildren();
    $("attach").hidden = true;
  }

  function send() {
    if (!attached) {
      const text = $("question").value.trim();
      if (mode === "thread" && changing() && changeBill(text)) return;
      ask();
      return;
    }
    const { kind, file, thumb } = attached;
    const text = $("question").value.trim() || instruction(kind);
    attached = null;
    $("attach").replaceChildren();
    $("attach").hidden = true;
    $("question").value = "";
    if (kind === "photo") scanPhoto(file, text, thumb);
    else importStatement(file, text);
  }

  // Wiring ---------------------------------------------------------------------------------------------------------

  // The chats list: hidden until the chats icon is pressed. On a wide NDC Assist screen it then docks at the left until
  // its hide icon is pressed (remembered on this browser); otherwise it is a drawer from the same icon. The drawer
  // is a scroll-snap strip (sheet | empty stop): a swipe, x, a tap outside or Esc slides it away, and it is closed once
  // the sheet has left the screen (IntersectionObserver), so every way out ends the same.
  const side = (() => {
    const node = $("chat-side");
    const scroller = node.querySelector(".side-scroller");
    const sheet = node.querySelector(".side-sheet");
    const opener = $("side-open");
    const wide = matchMedia("(min-width: 900px)");
    const KEPT = "ndc-assist-chats-shown";
    let shownDocked = false;
    try { shownDocked = localStorage.getItem(KEPT) === "1"; } catch { /* storage off: hidden by default */ }
    const wideAssist = () => document.body.dataset.view === "assist" && wide.matches;
    function keepShown(shown) {
      shownDocked = shown;
      try { localStorage.setItem(KEPT, shown ? "1" : "0"); } catch { /* storage off: for this visit only */ }
      place();
    }
    const behind = () => [$("chat"), document.querySelector(".top-bar"), document.querySelector("main.page")].filter(Boolean);
    const isOpen = () => node.hasAttribute("aria-modal");
    function closed() {
      if (!isOpen()) return;
      node.removeAttribute("aria-modal");
      if (node.matches(":popover-open")) node.hidePopover();
      behind().forEach((n) => { n.inert = false; });
      opener.setAttribute("aria-expanded", "false");
      if (!opener.hidden && opener.checkVisibility?.() !== false) opener.focus({ preventScroll: true });
    }
    async function open() {
      if (node.classList.contains("docked") || isOpen()) return;
      node.showPopover();
      node.setAttribute("aria-modal", "true");
      behind().forEach((n) => { n.inert = true; });
      opener.setAttribute("aria-expanded", "true");
      if (!CSS.supports("scroll-initial-target", "nearest")) {  // start off screen, so it slides in
        scroller.scrollTo({ left: scroller.offsetWidth, behavior: "instant" });
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
      }
      scroller.scrollTo({ left: 0, behavior: "auto" });
    }
    function close() {
      if (!isOpen()) return;
      if (still()) { closed(); return; }
      scroller.scrollTo({ left: scroller.offsetWidth, behavior: "auto" });
    }
    const shown = 1 / Math.max(window.innerWidth, 1);
    new IntersectionObserver((entries) => {
      if (entries.at(-1).intersectionRatio < shown && !node.classList.contains("docked")) closed();
    }, { root: node, threshold: [shown, 1] }).observe(sheet);
    if (!CSS.supports("animation-timeline: scroll()")) {  // the dim follows the swipe without scroll-driven animations
      scroller.addEventListener("scroll", () => {
        node.style.setProperty("--side-dim", String(Math.max(0, 1 - scroller.scrollLeft / Math.max(sheet.offsetWidth, 1))));
      });
    }
    // Docked on NDC Assist's own wide screen when shown; a drawer on a phone or over a page.
    function place() {
      const dock = wideAssist() && shownDocked;
      if (dock) { closed(); node.removeAttribute("role"); } else node.setAttribute("role", "dialog");
      node.classList.toggle("docked", dock);
      opener.hidden = dock;
      $("side-close").setAttribute("aria-label", dock ? "Hide chats" : "Close chats");
    }
    wide.addEventListener("change", place);
    new MutationObserver(place).observe(document.body, { attributes: true, attributeFilter: ["data-view"] });
    place();
    opener.addEventListener("click", () => {
      if (!wideAssist()) { open(); return; }
      keepShown(true);
      $("side-close").focus({ preventScroll: true });
    });
    $("side-close").addEventListener("click", () => {
      if (!node.classList.contains("docked")) { close(); return; }
      keepShown(false);
      opener.focus({ preventScroll: true });
    });
    node.addEventListener("click", (event) => { if (!sheet.contains(event.target)) close(); });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && isOpen()) { event.preventDefault(); close(); }
    }, true);
    return { open, close: () => { if (!node.classList.contains("docked")) close(); } };
  })();

  const pickPhoto = () => $("chat-photo").click();
  function pickStatement() { $("chat-statement").click(); }
  const menu = $("add-menu");
  const closeMenu = () => { menu.hidden = true; $("chat-add").setAttribute("aria-expanded", "false"); };
  $("chat-add").addEventListener("click", () => {
    const open = menu.hidden;
    menu.hidden = !open;
    $("chat-add").setAttribute("aria-expanded", String(open));
    if (open) menu.querySelector("button").focus();
  });
  $("add-bill").addEventListener("click", () => { closeMenu(); pickPhoto(); });
  $("add-statement").addEventListener("click", () => { closeMenu(); pickStatement(); });
  $("add-family").addEventListener("click", () => { closeMenu(); openReport("family"); });
  $("add-trend").addEventListener("click", () => { closeMenu(); openReport("trend"); });
  document.addEventListener("click", (event) => { if (!menu.hidden && !event.target.closest("#add-menu, #chat-add")) closeMenu(); });
  menu.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.preventDefault(); closeMenu(); $("chat-add").focus(); }  // the menu only, not NDC Assist
  });
  $("assist-sheet").addEventListener("toggle", (event) => {
    if (event.newState === "open" && !touch()) $("question").focus({ preventScroll: true });
    if (event.newState === "closed") closeMenu();
  });
  $("chat-photo").addEventListener("change", () => {
    const file = $("chat-photo").files[0];
    $("chat-photo").value = "";
    attach(file, "photo");
  });
  $("chat-statement").addEventListener("change", () => {
    const file = $("chat-statement").files[0];
    $("chat-statement").value = "";
    attach(file, "card");
  });
  $("quick-scan").addEventListener("click", pickPhoto);
  // "Upload receipt" on a card payment with no bill (Reconciliation): the bill is scanned here, with the payment named.
  document.addEventListener("scanfor", ({ detail: line }) => {
    const what = line.description ? ` at ${line.description}` : "";
    $("question").value = `The receipt for the transaction of ${money(Math.abs(line.amount_cents))}${what} on ${day(line.line_date)}`;
    pickPhoto();
  });
  $("quick-statement").addEventListener("click", pickStatement);
  $("quick-helpers").addEventListener("click", showHelpers);
  $("helpers-pill").addEventListener("click", () => (mode === "helpers" ? goHome() : showHelpers()));
  $("assist-back").addEventListener("click", goHome);
  // A new chat: the start screen, ready for a question, a scan or a statement. The chat left stays in the list.
  const newChat = () => { side.close(); goHome(); if (!touch()) $("question").focus({ preventScroll: true }); };
  $("new-chat").addEventListener("click", newChat);
  $("side-new").addEventListener("click", newChat);
  $("ask-form").addEventListener("submit", (event) => { event.preventDefault(); send(); });
  $("question").addEventListener("input", () => $("f-question").classList.remove("invalid"));

  // "Ask about this month" on Card statements asks here, in a new chat of its own named by the question (not added to
  // whichever chat was open).
  document.addEventListener("askreconciliation", (event) => {
    const question = `Summarize reconciliation for ${monthName(event.detail)}.`;
    app.show("assist");
    startThread(question, true);
    ask(question);
  });
  document.addEventListener("billsaved", (event) => {
    if (event.detail.from === "assist") return;
    if (pendingDraft && pendingDraft.draft.draft_id === event.detail.draft_id) {  // this chat's bill, saved on Receipts
      pendingDraft.parts?.row.replaceChildren(app.billLink({ bill_id: event.detail.id, person_id: event.detail.person_id,
        bill_date: event.detail.bill_date }, "See receipt"));
      pendingDraft.parts?.card.querySelector(".rc-picks")?.remove();
      pendingDraft.parts?.setTag({ tone: "positive", text: "Saved on Receipts", mark: "check" });
      pendingDraft = null;
      header();
    }
    refreshHome();
  });
  document.addEventListener("tabshown", (event) => { if (event.detail === "assist" && mode === "home") { refreshHome(); refreshList(); } });
  // Each resident's own chat: put away as it was, and brought back when that resident is picked again.
  const chats = new Map();
  let current = null;
  function putAway() {
    if (!current) return;
    asking++;  // an answer still on its way belongs to the chat being put away: it is dropped
    stopTimers();
    busy(false);
    status("");
    $("chat-messages").querySelectorAll(".bot-label.working").forEach((working) => {
      const bot = working.closest(".msg-bot");
      if (bot.previousElementSibling?.classList.contains("msg-mine")) bot.previousElementSibling.remove();
      bot.remove();
    });
    chats.set(current, { mode, title: $("chat-title").textContent, conversationId, pendingDraft,
      nodes: [...$("chat-messages").childNodes], top: thread.scrollTop });
  }
  function bringBack(id) {
    const kept = chats.get(id);
    pendingDraft = kept?.pendingDraft ?? null;
    if (kept?.mode !== "thread" || !kept.nodes.length) { goHome(); return; }
    conversationId = kept.conversationId;
    $("chat-messages").replaceChildren(...kept.nodes);
    setMode("thread", kept.title);
    thread.scrollTop = kept.top;
  }
  document.addEventListener("personchange", () => {
    refreshList();  // the side list is the resident's own chats
    putAway();
    clearAttachment(true);  // a photo picked for one resident never goes to another
    $("question").value = "";
    examples();
    current = person();
    bringBack(current);
  });
  // Links to the full pages (every bill, every card statement): NDC Assist steps aside for them.
  document.querySelectorAll(".page-link").forEach((link) => link.addEventListener("click", () => app.show(link.dataset.page)));

  setMode("home");
  examples();
})();
