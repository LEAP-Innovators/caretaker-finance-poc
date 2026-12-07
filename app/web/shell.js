// The page shell: NDC Assist first, the full pages, the person picker, and helpers every part uses (window.app).
// Two views (body[data-view]):
//   assist   NDC Assist fills the screen. It is what anyone sees first, on a phone or a computer.
//   pages    Receipts or Reconciliation, opened from a link in the chat, with a bar to go back; the orb opens NDC Assist
//            over them.
// A page that is shown sends "tabshown" with its name; NDC Assist opening (or coming back) sends "assist".
// A tab listens for "personchange" on document to reload its data.
// Moving between parts (one tab opens another at the right place):
//   app.uploadFor({ person_id, line_date, amount_cents, description })   NDC Assist, ready to scan the bill for a card line
//   app.showBill({ bill_id, person_id, bill_date })                      Receipts, the bill's row picked out
//   app.showPhoto({ bill_id, person_id, bill_date, shop?, total_cents? }) the original receipt photo, over any page
//   app.billLink(bill, text)                                             a link that does showPhoto, for answers and flags
//   app.open(page, month)                                                a page from a link in the chat, at that month
(() => {
  const picker = document.getElementById("person");
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  const mark = document.querySelector(".segmented .mark");
  const sheet = document.getElementById("assist-sheet");
  const body = document.body;
  let people = [];

  // No sign-in in the PoC: the API is called as the picked person's caretaker (see app/access.py).
  function request(path, options = {}) {
    const caller = people.find((p) => p.id === picker.value)?.caretaker_id;
    const headers = new Headers(options.headers);
    if (caller && !headers.has("X-Caller")) headers.set("X-Caller", caller);  // a page may act as someone else (SAFE)
    // Relative to the page, so the app also works under a path (a gateway's /<env>/<service>/), not only at /.
    return fetch(new URL(path.replace(/^\//, ""), document.baseURI), { ...options, headers });
  }

  async function api(path, options = {}) {
    const response = await request(path, options);
    const body = response.headers.get("content-type")?.includes("json") ? await response.json() : null;
    if (!response.ok) {
      const error = new Error(body?.detail ?? `HTTP ${response.status}`);
      error.reason = body?.detail;
      error.status = response.status;
      throw error;
    }
    return body;
  }

  // A file the API keeps (a policy's original), as a Blob: same caller header and relative path as api().
  async function file(path, options = {}) {
    const response = await request(path, options);
    if (!response.ok) {
      const error = new Error(`HTTP ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return response.blob();
  }

  const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

  window.app = {
    api,
    file,
    person: () => picker.value,
    personName: () => people.find((p) => p.id === picker.value)?.name ?? "",
    money: (cents) => (cents === null || cents === undefined ? "" : dollars.format(cents / 100)),
    // "52.73" or "$52.73" to 5273; null when it is not an amount.
    cents: (text) => {
      const clean = String(text ?? "").trim().replace(/^\$/, "").replace(/,/g, "");
      return /^\d{1,7}(\.\d{1,2})?$/.test(clean) ? Math.round(Number(clean) * 100) : null;
    },
    el: (tag, props = {}, ...children) => {
      const node = Object.assign(document.createElement(tag), props);
      node.append(...children);
      return node;
    },
    // "home" goes back to NDC Assist on its own screen; "assist" opens it (over a page when one is open); a page's
    // name opens that page.
    show: (name) => {
      if (name === "home") { view("assist"); return; }
      if (name === "assist") { if (!sheet.matches(":popover-open")) sheet.showPopover(); return; }
      view("pages");
      if (sheet.matches(":popover-open")) sheet.hidePopover();
      select(document.getElementById(`tab-${name}`));
    },
    // A link in the chat: that page, at the month the answer was about ("2026-11", or "" to keep the page's month).
    open: (page, month = "") => {
      if (/^\d{4}-\d{2}$/.test(month)) {
        if (page === "receipts" && document.getElementById("month")) document.getElementById("month").value = month;
        document.dispatchEvent(new CustomEvent("showmonth", { detail: { page, month } }));
      }
      app.show(page);
    },
    shown: (name) => (name === "assist" ? sheet.matches(":popover-open")
      : body.dataset.view === "pages" && !document.getElementById(`panel-${name}`).hidden),
    view: () => body.dataset.view,
    // The month every part looks at: the one picked on Receipts (November 2026 in the demo data).
    month: () => document.getElementById("month")?.value || "2026-11",
    caretaker: () => people.find((p) => p.id === picker.value) ?? null,
    // Bills are added in NDC Assist only: back to the chat, the photo picker open, the card payment named.
    uploadFor: (line) => {
      follow(line.person_id);
      view("assist");
      document.dispatchEvent(new CustomEvent("scanfor", { detail: line }));
    },
    showBill: (bill) => openReceipts(bill.person_id, "showbill", bill),
    showPhoto: (bill) => showPhoto(bill),
    // A bill read in the chat: Receipts shows it at the check step, where a person checks and saves it.
    checkDraft: (detail) => openReceipts(detail.person_id, "checkdraft", detail),
    billLink: (bill, text) => {
      const link = app.el("button", { type: "button", className: "btn ghost sm", textContent: text });
      link.addEventListener("click", () => app.showPhoto(bill));
      return link;
    },
  };

  // The original receipt: the photo it was saved from, in a dialog over whatever is open. Read as the resident's own
  // caretaker; a photo that comes back after another one was asked for is dropped.
  const viewer = document.getElementById("receipt-view");
  const shortDay = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  let viewing = null;
  let asked = 0;
  function viewState(state, text = "") {
    const img = document.getElementById("receipt-view-img");
    document.getElementById("receipt-view-wait").hidden = state !== "loading";
    document.getElementById("receipt-view-body").setAttribute("aria-busy", String(state === "loading"));
    img.hidden = state !== "shown";
    document.getElementById("receipt-view-state").textContent = text;
  }
  async function showPhoto(bill) {
    const ask = ++asked;
    viewing = bill;
    const total = bill.total_cents ?? bill.bill_total_cents;
    const when = /^\d{4}-\d{2}-\d{2}$/.test(bill.bill_date ?? "") ? shortDay.format(new Date(`${bill.bill_date}T00:00:00Z`)) : "";
    const about = [bill.shop, when, total == null ? "" : app.money(total)].filter(Boolean);
    document.getElementById("receipt-view-sub").textContent = about.join(" · ");
    const img = document.getElementById("receipt-view-img");
    const merchant = bill.shop ?? "";
    img.alt = `Receipt${merchant ? ` from ${merchant}` : ""}${when ? `, ${when}` : ""}`;
    document.getElementById("receipt-view-open").hidden = app.shown("receipts");
    viewState("loading");
    if (!viewer.open) viewer.showModal();
    const caller = people.find((p) => p.id === bill.person_id)?.caretaker_id
      ?? people.find((p) => p.id === picker.value)?.caretaker_id;
    try {
      const response = await fetch(new URL(`bills/${encodeURIComponent(bill.bill_id)}/photo`, document.baseURI),
        { headers: caller ? { "X-Caller": caller } : {} });
      if (ask !== asked) return;
      if (response.status === 404) { viewState("none", "No photo was kept for this receipt."); return; }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const url = URL.createObjectURL(await response.blob());
      if (ask !== asked) { URL.revokeObjectURL(url); return; }
      if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
      img.src = url;
      await img.decode().catch(() => {});
      if (ask === asked) viewState("shown");
    } catch {
      if (ask === asked) viewState("failed", "The receipt photo could not be loaded. Close and try again.");
    }
  }
  viewer.addEventListener("close", () => {
    if (viewer.open) return;  // a late close event after another receipt was opened: that one keeps loading
    asked++;
    const img = document.getElementById("receipt-view-img");
    if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
    img.removeAttribute("src");
    viewState("none");
  });
  document.getElementById("receipt-view-open").addEventListener("click", () => {
    const bill = viewing;
    viewer.close();
    if (bill) app.showBill(bill);
  });
  if (!("closedBy" in HTMLDialogElement.prototype)) {  // a tap outside closes it where closedby="any" is not known yet
    const outside = (event) => {
      const box = viewer.getBoundingClientRect();
      return event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
    };
    let pressedOutside = false;
    viewer.addEventListener("pointerdown", (event) => { pressedOutside = outside(event); });
    viewer.addEventListener("pointerup", (event) => { if (pressedOutside && outside(event)) viewer.close(); });
  }

  // Another tab sends the person to Receipts: the picker follows the person first, then Receipts gets the detail.
  function follow(personId) {
    if (personId && personId !== picker.value && people.some((p) => p.id === personId)) {
      picker.value = personId;
      picker.dispatchEvent(new Event("change"));
    }
  }
  function openReceipts(personId, type, detail) {
    follow(personId);
    app.show("receipts");
    document.dispatchEvent(new CustomEvent(type, { detail }));
  }

  // Segmented control: one mark slides behind the selected words. It slides only when a person picks a tab;
  // the first placement and a resize put it in place without moving.
  const segmented = document.querySelector(".segmented");
  function placeMark(slide = false) {
    const tab = tabs.find((t) => t.getAttribute("aria-selected") === "true");
    if (!tab || !mark) return;
    segmented.classList.toggle("ready", slide);
    mark.style.width = `${tab.offsetWidth}px`;
    mark.style.transform = `translateX(${tab.offsetLeft}px)`;
  }

  function select(tab) {
    tabs.forEach((other) => {
      const selected = other === tab;
      other.setAttribute("aria-selected", String(selected));
      other.tabIndex = selected ? 0 : -1;
      document.getElementById(other.getAttribute("aria-controls")).hidden = !selected;
    });
    placeMark(true);
    document.dispatchEvent(new CustomEvent("tabshown", { detail: tab.id.replace(/^tab-/, "") }));
  }

  // The resident picker and the account buttons sit in NDC Assist on its own screen, and in the bar on a page; on a
  // page the chat's money card names the resident instead of repeating the picker.
  const pickerLabel = document.querySelector('label[for="person"]');
  const bar = document.querySelector(".top-actions");
  function place() {
    const onPage = body.dataset.view === "pages";
    const slot = document.getElementById("person-slot");
    if (onPage) {
      document.getElementById("person-top").replaceChildren(pickerLabel, picker);
      slot.replaceChildren(app.el("p", { className: "person-line money-person-name" }));
      bar.append(document.getElementById("sign-out"), document.getElementById("theme"));
    } else {
      slot.replaceChildren(pickerLabel, picker);
      document.getElementById("assist-tools").append(document.getElementById("theme"));
      document.getElementById("account-slot").append(document.getElementById("sign-out"));
    }
    showPerson();
  }

  // NDC Assist on its own screen stays open; over a page, the close button, Esc or the orb put it away, and the chat
  // keeps its place for next time.
  function view(next) {
    const was = body.dataset.view;
    body.dataset.view = next;
    place();
    if (next === "assist") {
      if (!sheet.matches(":popover-open")) sheet.showPopover();
      else if (was !== next) document.dispatchEvent(new CustomEvent("tabshown", { detail: "assist" }));
      scrollTo({ top: 0 });
    }
  }
  sheet.addEventListener("toggle", (event) => {
    if (event.newState === "open") document.dispatchEvent(new CustomEvent("tabshown", { detail: "assist" }));
    else if (body.dataset.view === "assist") sheet.showPopover();  // its own screen: nothing to close to
  });
  document.getElementById("to-assist").addEventListener("click", () => view("assist"));
  sheet.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.defaultPrevented && body.dataset.view === "pages" && sheet.matches(":popover-open")) {
      sheet.hidePopover();
      document.getElementById("assist-orb").focus();
    }
  });

  // On a phone the orb steps aside while the page scrolls down, so it never sits on an amount, and comes back as soon
  // as the page scrolls up or reaches the end (where the page leaves room for it).
  const orb = document.getElementById("assist-orb");
  const phone = matchMedia("(max-width: 600px)");
  let lastY = scrollY;
  let queued = false;
  addEventListener("scroll", () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      const y = scrollY;
      const atEnd = innerHeight + y >= document.documentElement.scrollHeight - 8;
      if (!phone.matches || y < 120 || atEnd || y < lastY - 6) orb.classList.remove("tucked");
      else if (y > lastY + 6) orb.classList.add("tucked");
      lastY = y;
    });
  }, { passive: true });

  tabs.forEach((tab, n) => {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", (event) => {
      const to = { ArrowRight: n + 1, ArrowLeft: n - 1, Home: 0, End: tabs.length - 1 }[event.key];
      if (to === undefined) return;
      event.preventDefault();
      const next = tabs[(to + tabs.length) % tabs.length];
      select(next);
      next.focus();
    });
  });
  new ResizeObserver(() => placeMark()).observe(segmented);
  document.fonts?.ready.then(() => placeMark());
  view("assist");  // the first screen

  function showPerson() {
    const p = people.find((x) => x.id === picker.value);
    document.querySelectorAll(".person-line").forEach((line) => {
      line.textContent = p ? `${p.name} · ${p.fund_type} · ${p.caretaker}` : "";
    });
  }

  picker.addEventListener("change", () => { showPerson(); document.dispatchEvent(new Event("personchange")); });

  // Wait for every tab's script before the first "personchange", or a tab that loads late misses it.
  const ready = new Promise((done) => (document.readyState === "loading"
    ? document.addEventListener("DOMContentLoaded", done, { once: true }) : done()));

  Promise.all([api("/people"), ready]).then(([list]) => {
    people = list;
    picker.replaceChildren(...people.map((p) => app.el("option", { value: p.id, textContent: p.name })));
    showPerson();
    document.dispatchEvent(new Event("personchange"));
  });
  placeMark();
})();
