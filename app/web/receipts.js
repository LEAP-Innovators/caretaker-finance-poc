// Receipts tab: upload a receipt, check the draft, save it; list the person's receipts for a month.
// Other tabs open it through app.uploadFor (a transaction waiting for its receipt) and app.showBill (one picked out).
(() => {
  const { api, el, money, cents, person, personName } = window.app;
  const $ = (id) => document.getElementById(id);
  const MESSAGES = {
    reader_off: "The receipt reader is not switched on yet, so this photo can't be read.",
    receipt_reader_unavailable: "The receipt reader did not answer. Try again in a minute.",
    receipt_image_only: "That file is not a JPEG or PNG photo.",
    receipt_too_large: "That photo is over 4 MB.",
    receipt_dimensions: "That photo is too small or too large to read.",
    receipt_one_at_a_time: "The photo shows more than one receipt. Upload one receipt at a time.",
    receipt_redaction_needed: "The photo shows a full card number that could not be covered. Cover it and try again.",
    item_category_required: "Pick a category for every item.",
    invalid_shop: "Enter the merchant name.",
    invalid_bill_date: "Enter the receipt date.",
    bill_date_in_future: "The receipt date is in the future.",
    invalid_total: "Enter the total as an amount, for example 52.73.",
    invalid_tax: "Enter the tax as an amount, or leave it empty.",
    draft_already_saved: "This receipt is already recorded.",
    currency_unconfirmed: "This receipt may not be in US dollars. Check the amounts, then tick that they are in US dollars.",
  };
  // Which field a refusal belongs to, so the message sits under that field.
  const FIELD = { invalid_shop: "shop", invalid_bill_date: "date", bill_date_in_future: "date", invalid_total: "total", invalid_tax: "tax" };
  const TAX_HELP = "Leave empty if none.";
  const say = (error) => MESSAGES[error.reason] ?? "The receipt service did not answer. Try again.";
  app.receiptMessage = say;  // the chat scans receipts too, and says the same words when it fails
  const METHOD = { words: "From words", history: "Learned", shop: "From merchant", model: "Suggested" };
  const FLAG = { duplicate_bill: "Possible duplicate", amount_mismatch: "Amount mismatch", unusual_amount: "Unusual amount",
    unclear_bill: "Unclear receipt" };
  const ERROR_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>';
  const dayFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const monthFormat = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
  const day = (iso) => dayFormat.format(new Date(`${iso}T00:00:00Z`));
  const monthName = (value) => (value ? monthFormat.format(new Date(`${value}-01T00:00:00Z`)) : "all months");
  const badge = (tone, text, title) => el("span", { className: `badge ${tone}`, textContent: text, ...(title ? { title } : {}) });
  const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  // One smooth move between two layouts of the Receipts page (a view transition; the names are in app.css). Where
  // there is no motion to show (reduced motion, no support, the tab not on screen) the change just happens.
  let moving = null;
  function morph(update) {
    const shown = $("panel-receipts").checkVisibility?.() ?? !$("panel-receipts").hidden;
    if (still() || !document.startViewTransition || document.hidden || !shown) { update(); return Promise.resolve(); }
    moving?.skipTransition();  // a move still running ends at once; the new one starts from where things are now
    document.documentElement.classList.add("receipts-moving");
    const transition = document.startViewTransition(update);
    moving = transition;
    return transition.finished.catch(() => {}).finally(() => {
      if (moving === transition) { moving = null; document.documentElement.classList.remove("receipts-moving"); }
    });
  }
  // A figure that changes counts to its new value instead of jumping (the month total after a save).
  function countTo(node, value, format) {
    const from = Number(node.dataset.value);
    node.dataset.value = String(value);
    if (still() || !Number.isFinite(from) || from === value) {  // no earlier value (it was loading): just show it
      node.textContent = format(value);
      return;
    }
    const start = performance.now();
    const step = (now) => {
      if (node.dataset.value !== String(value)) return;  // a newer value took over
      const t = Math.min(1, (now - start) / 700);
      node.textContent = format(Math.round(from + (value - from) * (1 - (1 - t) ** 3)));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  let categories = [];
  let draft = null;
  let photoUrl = null;
  let forLine = null;  // the card payment the person was sent here to upload a bill for
  let reads = 0;  // each photo read gets a number; an answer that comes back after something newer is dropped

  const loadCategories = () => api("/receipts/categories").then((list) => { categories = list; }).catch(() => {});
  loadCategories();

  // Step 1: choose a photo and read it. The chosen photo shows in the well, and again beside the check step.
  const drop = $("drop");
  const uploadIcon = $("drop-icon").innerHTML;
  function showChosen() {
    const file = $("photo").files[0];
    if (photoUrl && photoUrl !== $("d-photo").getAttribute("src")) URL.revokeObjectURL(photoUrl);
    photoUrl = file ? URL.createObjectURL(file) : null;
    $("photo-name").textContent = file ? file.name : "Choose a photo";
    if (file) $("drop-icon").replaceChildren(el("img", { src: photoUrl, alt: "" }));
    else $("drop-icon").innerHTML = uploadIcon;
  }
  $("photo").addEventListener("change", () => { showChosen(); status($("scan-status"), ""); });
  ["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, () => drop.classList.add("over")));
  ["dragleave", "drop"].forEach((type) => drop.addEventListener(type, () => drop.classList.remove("over")));

  function status(node, text, tone = "") {
    node.className = `status ${node.classList.contains("grow") ? "grow" : ""} ${tone === "error" ? "error" : ""}`;
    node.replaceChildren();
    if (!text) return;
    if (tone === "error") node.insertAdjacentHTML("beforeend", ERROR_ICON);
    if (tone === "saved") node.append(badge("positive dot", "Saved"));
    if (tone === "flagged") node.append(badge("warning dot", "Saved, check it"));
    node.append(el("span", { textContent: text }));
  }

  function busy(button, on, label) {
    button.disabled = on;
    button.replaceChildren(...(on ? [el("span", { className: "spinner", ariaHidden: "true" })] : []), label);
  }

  $("scan-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = $("photo").files[0];
    if (!file) { status($("scan-status"), "Choose a photo of a receipt first.", "error"); return; }
    const form = new FormData();
    const who = person();
    const ticket = ++reads;
    form.append("photo", file);
    form.append("person_id", who);
    busy($("scan-button"), true, "Reading…");
    drop.classList.add("reading");
    drop.setAttribute("aria-busy", "true");
    status($("scan-status"), "Reading the receipt. This can take a few seconds.");
    // Read for one resident: if the resident changed (or another read started) meanwhile, the answer is dropped,
    // so a bill is never shown, or saved, under someone else's name.
    const current = () => ticket === reads && who === person();
    try {
      const read = await api("/receipts/scan", { method: "POST", body: form });
      if (!current()) return;
      draft = read;
      if (!categories.length) await loadCategories();
      if (!current()) { draft = null; return; }
      reading(false);  // the sweep stops before the check step moves in
      status($("scan-status"), "");
      showDraft();
    } catch (error) {
      if (current()) status($("scan-status"), say(error), "error");
    } finally {
      if (ticket === reads) { busy($("scan-button"), false, "Read receipt"); reading(false); }
    }
  });

  function reading(on) {
    drop.classList.toggle("reading", on);
    if (!on) drop.removeAttribute("aria-busy");
  }

  // Step 2: check the draft.
  function fieldMessage(name, text, invalid) {
    $(`f-${name}`).classList.toggle("invalid", invalid);
    const help = $(`h-${name}`);
    help.replaceChildren();
    if (invalid) help.insertAdjacentHTML("beforeend", ERROR_ICON);
    if (text) help.append(el("span", { textContent: text }));
  }

  function clearErrors() {
    ["shop", "date", "total", "tax"].forEach((name) => fieldMessage(name, name === "tax" ? TAX_HELP : "", false));
    status($("draft-error"), "");
    document.querySelectorAll("#d-items select").forEach((s) => s.classList.remove("invalid"));
  }

  // The check step moves in as one motion: Step 1 and the bill list glide away, the check card rises into view.
  function showDraft() {
    morph(fillDraft);
  }

  function fillDraft() {
    if (!draft) return;  // the resident changed in the frame before the move began: nothing to show
    const form = $("draft");
    const wasHidden = form.hidden;
    form.hidden = false;
    form.classList.remove("enter", "leave");
    if (wasHidden && !moving && !still()) {  // no view transition here: the card's own rise
      void form.offsetWidth;
      form.classList.add("enter");
    }
    $("d-photo").src = photoUrl ?? "";
    $("scan-button").classList.replace("primary", "outline");
    clearErrors();
    $("d-shop").value = draft.shop ?? "";
    $("d-date").value = draft.bill_date ?? "";
    $("d-total").value = draft.total_cents == null ? "" : (draft.total_cents / 100).toFixed(2);
    $("d-tax").value = draft.tax_cents == null ? "" : (draft.tax_cents / 100).toFixed(2);
    const unsure = { shop: "shop", bill_date: "date", total_cents: "total", tax_cents: "tax" };
    draft.needs_check.filter((key) => unsure[key]).forEach((key) => fieldMessage(unsure[key], "Not read clearly. Check it.", false));
    const copies = draft.possible_duplicate_of;
    $("duplicate-note").hidden = !copies.length;
    $("currency-note").hidden = !draft.needs_check.includes("currency");
    $("currency-ok").checked = false;
    $("duplicate-text").textContent = copies.length
      ? `${personName()} already has a receipt from this merchant with the same total and date. You can still save it; it will be marked as a possible duplicate and not counted twice.`
      : "";
    $("d-items").replaceChildren(...draft.items.map((item, n) => {
      const select = el("select", { className: "control sm" });
      select.setAttribute("aria-label", `Category for ${item.description ?? "item"}`);
      select.dataset.index = n;
      select.append(el("option", { value: "", textContent: "Pick one" }),
        ...categories.map((c) => el("option", { value: c, textContent: c[0].toUpperCase() + c.slice(1), selected: c === item.category })));
      select.addEventListener("change", () => select.classList.remove("invalid"));
      const how = item.needs_check ? badge("warning dot", "Check") : METHOD[item.method] ? badge("neutral", METHOD[item.method]) : "";
      return el("tr", {},
        cell("cell-main lead", "", item.description ?? "Item"),
        cell("num", "Qty", item.quantity ?? ""),
        cell("num lead-figure", "Amount", money(item.total_cents)),
        cell("block", "Category", el("div", { className: "category-cell" }, select, how)));
    }));
    if (!CSS.supports("animation-delay: calc(sibling-index() * 0.1s)")) {
      [...$("d-items").children].forEach((row, n) => row.style.setProperty("--sibling-index", n + 1));
    }
    // Inside a view transition the page is put in place at once and the transition animates the way there.
    form.scrollIntoView({ behavior: moving || still() ? "instant" : "smooth", block: "start" });
    $("draft-title").focus({ preventScroll: true });
  }

  // The check step folds away and the page goes back to Step 1 in one motion, handing the one primary action back.
  function closeDraft() {
    const form = $("draft");
    draft = null;
    $("scan-button").classList.replace("outline", "primary");
    if (form.hidden) return;
    const below = $("scan-form").getBoundingClientRect().top < 0;  // Step 1 is above the screen: bring it back
    morph(() => {
      form.hidden = true;
      form.classList.remove("enter", "leave");
      if (below) $("scan-form").scrollIntoView({ behavior: moving ? "instant" : still() ? "auto" : "smooth", block: "start" });
    });
  }

  function cell(className, label, ...children) {
    const td = el("td", { className }, ...children);
    td.dataset.label = label;
    return td;
  }

  $("cancel-button").addEventListener("click", () => {
    closeDraft();
    $("scan-button").focus({ preventScroll: true });
  });

  $("draft").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearErrors();
    const total = cents($("d-total").value);
    const taxText = $("d-tax").value.trim();
    const tax = taxText ? cents(taxText) : null;
    const selects = [...document.querySelectorAll("#d-items select")];
    let problem = false;
    if (!$("d-shop").value.trim()) { fieldMessage("shop", MESSAGES.invalid_shop, true); problem = true; }
    if (!$("d-date").value) { fieldMessage("date", MESSAGES.invalid_bill_date, true); problem = true; }
    if (total === null) { fieldMessage("total", MESSAGES.invalid_total, true); problem = true; }
    if (taxText && tax === null) { fieldMessage("tax", MESSAGES.invalid_tax, true); problem = true; }
    const currencyAsked = !$("currency-note").hidden;
    if (currencyAsked && !$("currency-ok").checked) {
      status($("draft-error"), MESSAGES.currency_unconfirmed, "error");
      $("currency-ok").focus();
      return;
    }
    const missing = selects.filter((s) => !s.value);
    missing.forEach((s) => s.classList.add("invalid"));
    if (missing.length) {
      status($("draft-error"), missing.length === 1 ? "Pick a category for 1 item." : `Pick a category for ${missing.length} items.`, "error");
      problem = true;
    }
    if (problem) { ($("draft").querySelector(".invalid input, select.invalid") ?? $("d-shop")).focus(); return; }
    const items = draft.items.map((item, n) => ({
      description: item.description, quantity: item.quantity, total_cents: item.total_cents,
      category: selects[n].value || null,
    }));
    busy($("save-button"), true, "Saving…");
    try {
      const draftId = draft.draft_id;
      const who = person(), whoName = personName();  // the resident it is saved for, even if another is picked meanwhile
      const saved = await api(`/receipts/${draftId}/save`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ shop: $("d-shop").value, bill_date: $("d-date").value, total_cents: total, tax_cents: tax, items,
          ...(currencyAsked ? { currency_confirmed: true } : {}) }),
      });
      if (who !== person()) {  // another resident is on screen now: their page is left as it is
        document.dispatchEvent(new CustomEvent("billsaved", { detail: { ...saved, person_id: who, draft_id: draftId, from: "receipts" } }));
        status($("scan-status"), `The ${saved.shop} receipt was saved for ${whoName}.`, "saved");
        return;
      }
      closeDraft();
      $("scan-form").reset();
      showChosen();
      const matched = saved.matched_card_lines ?? [];
      const text = matched.length
        ? `${saved.shop}, ${money(saved.total_cents)}. It reconciles the transaction of ${money(Math.abs(matched[0].amount_cents))} on ${day(matched[0].line_date)}.`
        : `${saved.shop}, ${money(saved.total_cents)}, ${day(saved.bill_date)}.`;
      status($("scan-status"), saved.flags.length ? saved.flags[0].detail : text, saved.flags.length ? "flagged" : "saved");
      if (forLine && matched.some((m) => !forLine.card_line_id || m.card_line_id === forLine.card_line_id)) showForLine(null);
      $("photo").focus({ preventScroll: true });
      const sameMonth = $("month").value === saved.bill_date.slice(0, 7);
      $("month").value = saved.bill_date.slice(0, 7);
      loadBills(saved.id, false, sameMonth);  // same month: the list stays, the new bill slides in, the totals count up
      document.dispatchEvent(new CustomEvent("billsaved", { detail: { ...saved, person_id: person(), draft_id: draftId, from: "receipts" } }));
    } catch (error) {
      if (FIELD[error.reason]) fieldMessage(FIELD[error.reason], say(error), true);
      else status($("draft-error"), say(error), "error");
    } finally {
      busy($("save-button"), false, "Save receipt");
    }
  });

  // The ledger: the person's saved bills for a month. Waiting, empty and failed each have their own state.
  let loading = 0;
  function showBillsState(state) {
    $("bills-table").hidden = state !== "rows" && state !== "loading";
    $("bills-empty").hidden = state !== "empty";
    $("bills-failed").hidden = state !== "failed";
  }

  function skeletonRows() {
    const widths = [["40%", "70%", "55%", "50%", "60%"], ["35%", "60%", "40%", "45%", "60%"], ["45%", "50%", "60%", "55%", "60%"]];
    return widths.map((row) => el("tr", { ariaHidden: "true" }, ...row.map((w, n) => {
      const bar = el("span", { className: "skeleton" });
      bar.style.width = w;
      if (n === 3) bar.style.marginLeft = "auto";
      return cell(n === 3 ? "num" : "", "", bar);
    })));
  }

  // quiet: a reload after a save in the month on screen keeps what is shown until the new list arrives (no loading
  // bars flashing), then the totals count up to their new values.
  async function loadBills(savedId = null, reveal = false, quiet = false) {
    if (!person()) return;
    const figures = ["month-total", "month-count", "month-flags"];
    if (!quiet) {
      figures.forEach((id) => { delete $(id).dataset.value; });
      $("month-total").replaceChildren(el("span", { className: "skeleton big" }));
      $("month-count").replaceChildren(el("span", { className: "skeleton small" }));
      $("month-flags").replaceChildren(el("span", { className: "skeleton small" }));
    }
    const ticket = ++loading;
    const month = $("month").value;
    $("bills-title").textContent = "Receipts";
    $("bills").setAttribute("aria-busy", "true");
    if (!quiet) {
      $("bills-caption").textContent = `${personName()}, ${monthName(month)}`;
      $("bills").replaceChildren(...skeletonRows());
      showBillsState("loading");
    }
    let bills;
    try {
      bills = await api(`/bills?person_id=${encodeURIComponent(person())}${month ? `&month=${month}` : ""}`);
    } catch {
      if (ticket === loading) {
        showBillsState("failed");
        $("bills").removeAttribute("aria-busy");
        figures.forEach((id) => { delete $(id).dataset.value; $(id).textContent = "–"; });
      }
      return;
    }
    if (ticket !== loading) return;
    $("bills").removeAttribute("aria-busy");
    const flagged = bills.filter((b) => b.open_flags.length).length;
    // A possible duplicate stays in the list (marked) but is never counted: not in the total, not in the number of receipts.
    const counted = bills.filter((b) => !b.duplicate_of).length;
    const copies = bills.length - counted;
    $("bills-caption").textContent = `${personName()}, ${monthName(month)}: ${counted} ${counted === 1 ? "receipt" : "receipts"}`
      + (copies ? `, and ${copies} possible ${copies === 1 ? "duplicate" : "duplicates"} not counted` : "");
    countTo($("month-total"), bills.reduce((sum, b) => sum + (b.duplicate_of ? 0 : b.total_cents), 0), money);
    $("month-caption").textContent = `${personName()}, ${monthName(month)}`;
    countTo($("month-count"), counted, String);
    countTo($("month-flags"), flagged, String);
    $("bills-empty-text").textContent = `Nothing is saved for ${personName()} in ${monthName(month)}. To add a receipt, scan it in NDC Assist.`;
    showBillsState(bills.length ? "rows" : "empty");
    $("bills").replaceChildren(...bills.map((bill) => el("tr", { className: bill.id === savedId ? "new" : "", id: `bill-${bill.id}` },
      cell("nowrap", "Date", day(bill.bill_date)),
      cell("cell-main lead", "Merchant", bill.shop, ...bill.open_flags.map((f) => [" ", badge("warning dot", FLAG[f.kind] ?? "Exception", f.detail)]).flat()),
      cell("", "Expense categories", el("span", { className: "badges" },
        ...[...new Set(bill.items.map((i) => i.category))].map((c) => badge("neutral", c[0].toUpperCase() + c.slice(1))))),
      cell("num lead-figure", "Total", money(bill.total_cents)),
      cell("receipt-cell", "Receipt", app.billLink({ bill_id: bill.id, person_id: bill.person_id ?? person(), bill_date: bill.bill_date,
        shop: bill.shop, total_cents: bill.total_cents }, "View")))));
    const row = reveal && savedId ? document.getElementById(`bill-${savedId}`) : null;
    if (row) {
      row.tabIndex = -1;
      row.scrollIntoView({ behavior: still() ? "auto" : "smooth", block: "center" });
      row.focus({ preventScroll: true });
    }
  }

  // Sent here for a card payment that has no bill yet: say which one, and get the photo picker ready.
  function showForLine(line) {
    forLine = line;
    $("for-line").hidden = !line;
    $("for-line-text").textContent = line
      ? `The card paid ${money(Math.abs(line.amount_cents))} at ${line.description} on ${day(line.line_date)}. Upload its receipt and the transaction will be reconciled.`
      : "";
  }

  document.addEventListener("uploadfor", (event) => {
    showForLine(event.detail);
    $("scan-form").scrollIntoView({ behavior: still() ? "auto" : "smooth", block: "start" });
    $("photo").focus({ preventScroll: true });
  });

  // A bill read in the chat: the same photo goes in the well and the draft opens at the check step.
  document.addEventListener("checkdraft", async (event) => {
    const { draft: read, file } = event.detail;
    reads++;  // this draft is newer than any read still running on this tab
    busy($("scan-button"), false, "Read receipt");
    reading(false);
    const files = new DataTransfer();
    files.items.add(file);
    $("photo").files = files.files;
    showChosen();
    showForLine(null);
    status($("scan-status"), "");
    draft = read;
    if (!categories.length) await loadCategories();
    showDraft();
  });

  // Sent here to see one bill (from an answer or a flag): its month, its row picked out.
  document.addEventListener("showbill", (event) => {
    const { bill_id: billId, bill_date: billDate } = event.detail;
    $("month").value = billDate ? billDate.slice(0, 7) : "";
    loadBills(billId, true);
  });

  // A bill saved from the Assist chat: the list and totals here catch up when it is in the month on screen.
  document.addEventListener("billsaved", (event) => {
    const saved = event.detail;
    if (saved.from === "receipts" || saved.person_id !== person()) return;
    if ($("month").value === saved.bill_date.slice(0, 7)) loadBills(saved.id, false, true);
  });

  $("bills-retry").addEventListener("click", () => loadBills());
  $("month").addEventListener("change", () => loadBills());
  document.addEventListener("personchange", () => {
    const wasReading = $("scan-button").disabled;
    reads++;  // a read still running belongs to the resident before
    busy($("scan-button"), false, "Read receipt");
    reading(false);
    const wasChecking = draft !== null || wasReading;
    closeDraft();
    showForLine(null);
    $("scan-form").reset();  // a photo chosen for one resident never stays ready to read for the next
    showChosen();
    status($("scan-status"), wasReading
      ? `Reading stopped because the resident changed. Read the photo again to save it for ${personName()}.`
      : wasChecking ? `The receipt you were checking was not saved. Read it again to save it for ${personName()}.` : "");
    if (app.shown("receipts")) loadBills();
  });
  // NDC Assist is the first screen: this page loads its bills when it is opened.
  document.addEventListener("tabshown", (event) => { if (event.detail === "receipts") loadBills(); });
})();
