// The page shell: tabs, the person picker, the theme, and helpers every tab uses (window.app).
// A tab listens for "personchange" on document to reload its data.
// Moving between parts (one tab opens another at the right place):
//   app.uploadFor({ person_id, line_date, amount_cents, description })   Receipts, ready to upload the bill for a card line
//   app.showBill({ bill_id, person_id, bill_date })                      Receipts, the bill's row picked out
//   app.billLink(bill, text)                                             a link that does showBill, for answers and flags
(() => {
  const picker = document.getElementById("person");
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  const mark = document.querySelector(".segmented .mark");
  const root = document.documentElement;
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
    show: (name) => select(document.getElementById(`tab-${name}`)),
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
  }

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

  // Theme starts where the machine is; the button sets a target, it does not flip a mode. Not stored.
  const themeButton = document.getElementById("theme");
  const isDark = () => root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  function showTheme() {
    const dark = isDark();
    themeButton.setAttribute("aria-label", dark ? "Switch to light" : "Switch to dark");
    themeButton.querySelector(".icon-moon").hidden = dark;
    themeButton.querySelector(".icon-sun").hidden = !dark;
  }
  // The whole page changes theme in one frame; colour transitions would repaint it control by control.
  themeButton.addEventListener("click", () => {
    root.classList.add("theme-switching");
    root.dataset.theme = isDark() ? "light" : "dark";
    showTheme();
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-switching")));
  });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", showTheme);
  showTheme();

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
