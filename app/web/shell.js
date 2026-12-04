// The page shell: tabs, the NDC Assist orb, the person picker, and helpers every tab uses (window.app).
// A tab that is shown sends "tabshown" with its name; opening NDC Assist (the orb, on every page) sends "assist".
// A tab listens for "personchange" on document to reload its data.
// Moving between parts (one tab opens another at the right place):
//   app.uploadFor({ person_id, line_date, amount_cents, description })   Receipts, ready to upload the bill for a card line
//   app.showBill({ bill_id, person_id, bill_date })                      Receipts, the bill's row picked out
//   app.billLink(bill, text)                                             a link that does showBill, for answers and flags
(() => {
  const picker = document.getElementById("person");
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  const mark = document.querySelector(".segmented .mark");
  const sheet = document.getElementById("assist-sheet");
  let people = [];

  // No sign-in in the PoC: the API is called as the picked person's caretaker (see app/access.py).
  async function api(path, options = {}) {
    const caller = people.find((p) => p.id === picker.value)?.caretaker_id;
    const headers = new Headers(options.headers);
    if (caller) headers.set("X-Caller", caller);
    // Relative to the page, so the app also works under a path (a gateway's /<env>/<service>/), not only at /.
    const response = await fetch(new URL(path.replace(/^\//, ""), document.baseURI), { ...options, headers });
    const body = response.headers.get("content-type")?.includes("json") ? await response.json() : null;
    if (!response.ok) {
      const error = new Error(body?.detail ?? `HTTP ${response.status}`);
      error.reason = body?.detail;
      throw error;
    }
    return body;
  }

  const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

  window.app = {
    api,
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
    // "assist" opens NDC Assist over the page; a tab's name shows that tab (and puts NDC Assist away).
    show: (name) => {
      if (name === "assist") { if (!sheet.matches(":popover-open")) sheet.showPopover(); return; }
      if (sheet.matches(":popover-open")) sheet.hidePopover();
      select(document.getElementById(`tab-${name}`));
    },
    shown: (name) => (name === "assist" ? sheet.matches(":popover-open") : !document.getElementById(`panel-${name}`).hidden),
    // The month every part looks at: the one picked on Receipts (November 2026 in the demo data).
    month: () => document.getElementById("month")?.value || "2026-11",
    caretaker: () => people.find((p) => p.id === picker.value) ?? null,
    uploadFor: (line) => openReceipts(line.person_id, "uploadfor", line),
    showBill: (bill) => openReceipts(bill.person_id, "showbill", bill),
    // A bill read in the chat: Receipts shows it at the check step, where a person checks and saves it.
    checkDraft: (detail) => openReceipts(detail.person_id, "checkdraft", detail),
    billLink: (bill, text) => {
      const link = app.el("button", { type: "button", className: "btn ghost sm", textContent: text });
      link.addEventListener("click", () => app.showBill(bill));
      return link;
    },
  };

  // Another tab sends the person to Receipts: the picker follows the person first, then Receipts gets the detail.
  function openReceipts(personId, type, detail) {
    if (personId && personId !== picker.value && people.some((p) => p.id === personId)) {
      picker.value = personId;
      picker.dispatchEvent(new Event("change"));
    }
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

  // NDC Assist: the orb opens it over the page (the page stays usable beside it); the close button, Esc or the orb
  // again put it away, and the chat keeps its place for next time.
  sheet.addEventListener("toggle", (event) => {
    if (event.newState === "open") document.dispatchEvent(new CustomEvent("tabshown", { detail: "assist" }));
  });
  sheet.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.defaultPrevented && sheet.matches(":popover-open")) {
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
