// The cards NDC Assist shows in the chat, as A2UI v1.0 surfaces (https://a2ui.org/specification/v1.0-a2ui/), drawn by
// app/web/a2ui.js like every answer (app/summarizer/a2ui.py). Data in, one createSurface message out: components from
// the A2UI basic catalog (Card, Column, Row, List, Text, Button, ChoicePicker) and the data they show. No HTML, and a
// Button only names an action; the page decides what it does.
//
//   bill(draft, {resident, match, categories})          a bill read from a photo: the total, what was read, the
//                                                        categories to confirm, and Save / Edit (actions save_bill,
//                                                        edit_bill; save_bill's context carries the picked categories)
//   statement(result, space, {resident, month})         a card statement matched to saved bills: Review / Ask
//                                                        (actions open_page, ask)
//   unsureFields(draft), unsureItems(draft)              what must be looked at before a bill can be saved
//
// `@metadata` hints (other renderers may ignore them): style (which look a part takes), tone and mark (a badge's colour
// and icon), part (a name the page uses to find the piece again), numeric (a money figure).
(function (root) {
  const VERSION = "1.0";
  const BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json";
  const UNSURE = { shop: "shop", bill_date: "date", total_cents: "total", tax_cents: "tax" };

  const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
  const money = (cents) => (cents == null ? "" : dollars.format(cents / 100));
  const utc = (iso) => new Date(`${iso}T00:00:00Z`);
  const dayFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const longDayFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "2-digit", year: "numeric", timeZone: "UTC" });
  const monthFormat = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
  const day = (iso) => dayFormat.format(utc(iso));
  const label = (c) => c[0].toUpperCase() + c.slice(1);

  const unsureFields = (draft) => (draft.needs_check ?? []).filter((key) => UNSURE[key]).length
    + ["shop", "bill_date", "total_cents"].filter((key) => draft[key] == null || draft[key] === "").length;
  const unsureItems = (draft) => (draft.items ?? []).filter((item) => !item.category || item.needs_check);

  const text = (id, path, style, more = {}) => ({ id, component: "Text", text: { "@path": path },
    ...(more.variant ? { variant: more.variant } : {}), "@metadata": { style, ...(more.meta ?? {}) } });
  const button = (id, words, variant, name, context = {}) => [
    { id, component: "Button", child: `${id}_text`, ...(variant ? { variant } : {}),
      action: { event: { name, context } }, "@metadata": { size: "regular" } },
    { id: `${id}_text`, component: "Text", text: words },
  ];

  // The parts every card shares: the eyebrow and figure, a badge, the fields in two columns, the buttons, a note.
  function card(surfaceId, data, middle, buttons) {
    return {
      version: VERSION,
      createSurface: {
        surfaceId, catalogId: BASIC, dataModel: data,
        components: [
          { id: "root", component: "Card", child: "body" },
          { id: "body", component: "Column", children: ["head", "fields", ...middle.ids, "actions", "note"] },
          { id: "head", component: "Row", children: ["heading", "tag"], "@metadata": { style: "head" } },
          { id: "heading", component: "Column", children: ["eyebrow", "figure"], "@metadata": { style: "heading" } },
          text("eyebrow", "/eyebrow", "eyebrow", { variant: "caption" }),
          text("figure", "/figure", "figure", { meta: { numeric: true } }),
          text("tag", "/tag/text", "badge", { meta: { tone: data.tag.tone, mark: data.tag.mark ?? "", part: "tag" } }),
          { id: "fields", component: "List", children: { path: "/fields", componentId: "field" }, "@metadata": { style: "fields" } },
          { id: "field", component: "Column", children: ["field_name", "field_value"] },
          text("field_name", "name", "field-name", { variant: "caption" }),
          text("field_value", "value", "field-value"),
          ...middle.components,
          { id: "actions", component: "Row", children: buttons.map((b) => b[0].id), "@metadata": { style: "actions", part: "actions" } },
          ...buttons.flat(),
          { id: "note", component: "Text", text: "", "@metadata": { style: "note", part: "note" } },
        ],
      },
    };
  }

  function bill(draft, { resident = "", match = null, categories = [] } = {}) {
    const look = unsureFields(draft);
    const guessed = unsureItems(draft);
    const items = draft.items?.length ?? 0;
    const kinds = [...new Set((draft.items ?? []).map((i) => i.category).filter(Boolean))].map(label).join(", ");
    const fields = [
      { name: "Resident", value: resident }, { name: "Merchant", value: draft.shop || "Not read" },
      { name: "Date", value: draft.bill_date ? longDayFormat.format(utc(draft.bill_date)) : "Not read", mono: true },
      { name: "Items", value: `${items} ${items === 1 ? "item" : "items"}${kinds ? ` · ${kinds}` : ""}` },
    ];
    if (draft.tax_cents != null) fields.push({ name: "Tax", value: money(draft.tax_cents), mono: true });
    if (match) fields.push({ name: "Transaction", value: `${day(match.line_date)} · ${money(Math.abs(match.amount_cents))}`, mono: true });
    const toCheck = look + guessed.length;
    // The card shows this scan only, never other receipts: a possible duplicate is raised when it is saved.
    const tag = match ? { text: "Reconciled", tone: "accent", mark: "check" }
      : toCheck ? { text: toCheck === 1 ? "1 to review" : `${toCheck} to review`, tone: "warning" } : { text: "Read", tone: "accent", mark: "check" };
    // Items whose category is a guess are confirmed on the card; a shop, date or total not read clearly needs Edit,
    // beside the photo.
    const picks = look || !categories.length ? [] : guessed.map((item) => ({
      index: draft.items.indexOf(item), name: item.description ?? "Item", amount: money(item.total_cents),
      label: `Category for ${item.description ?? "item"}`, category: item.category ? [item.category] : [] }));
    const data = { draft_id: draft.draft_id, eyebrow: "Receipt total", figure: draft.total_cents == null ? "Not read" : money(draft.total_cents),
      tag, fields, picks, picks_title: picks.length === 1 ? "Confirm this item's category" : "Confirm these items' categories",
      categories: categories.map((c) => ({ label: label(c), value: c })) };
    const middle = picks.length ? { ids: ["picks"], components: [
      { id: "picks", component: "Column", children: ["picks_title", "pick_list"], "@metadata": { style: "picks", part: "picks" } },
      text("picks_title", "/picks_title", "pick-title"),
      { id: "pick_list", component: "List", children: { path: "/picks", componentId: "pick" }, "@metadata": { style: "plain" } },
      { id: "pick", component: "Row", children: ["pick_name", "pick_amount", "pick_choice"], "@metadata": { style: "pick" } },
      text("pick_name", "name", "pick-name"),
      text("pick_amount", "amount", "pick-amount", { meta: { numeric: true } }),
      { id: "pick_choice", component: "ChoicePicker", label: { "@path": "label" }, variant: "mutuallyExclusive",
        options: { "@path": "/categories" }, value: { "@path": "category" }, "@metadata": { placeholder: "Pick one" } },
    ] } : { ids: [], components: [] };
    const context = { draft_id: { "@path": "/draft_id" }, picks: { "@path": "/picks" } };
    const buttons = look || (guessed.length && !picks.length)
      ? [button("check", "Check and save", "primary", "edit_bill", context)]
      : [button("save", "Save receipt", "primary", "save_bill", context), button("edit", "Edit", null, "edit_bill", context)];
    return card(`bill-${draft.draft_id}`, data, middle, buttons);
  }

  // The whole month (space), not only this upload: an upload of transactions already in adds none, and the month's
  // figure must still read right.
  const monthFigure = (result, space) => `${space?.reconciled ?? result.matched} of ${space?.lines ?? result.lines}`;

  // What the chat says after an upload: what it added (when some were already in), then where the month stands.
  function statementSummary(result, space) {
    const before = result.already_in ?? 0;
    const added = result.lines;
    const plural = (n) => (n === 1 ? "transaction" : "transactions");
    const lead = before && !added ? `All ${before} ${plural(before)} ${before === 1 ? "was" : "were"} already in, so nothing was added. `
      : before ? `Added ${added} new ${plural(added)}; ${before} ${before === 1 ? "was" : "were"} already in. ` : "";
    const open = space ? space.flags.length : null;
    const total = space?.lines ?? result.lines;
    return `${lead}${monthFigure(result, space)} ${plural(total)} ${total === 1 ? "is" : "are"} reconciled with receipts.`
      + (open ? ` ${open} ${open === 1 ? "exception needs" : "exceptions need"} review.` : open === 0 ? " No exceptions." : "");
  }

  function statement(result, space, { resident = "", month = "" } = {}) {
    const open = space ? space.flags.length : null;
    const fields = [{ name: "Resident", value: resident }, { name: "Month", value: month ? monthFormat.format(utc(`${month}-01`)) : "" }];
    if (space) fields.push({ name: "Transactions", value: money(space.card_cents), mono: true },
      { name: "Reconciled", value: money(space.reconciled_cents ?? space.matched_cents), mono: true });
    const data = { eyebrow: "Reconciliation", figure: monthFigure(result, space), fields,
      tag: open ? { text: open === 1 ? "1 exception" : `${open} exceptions`, tone: "warning" } : { text: "All reconciled", tone: "accent", mark: "check" },
      month };
    // Anything to check is gone through right here in the chat (the answer lists it with its buttons); the full page
    // is one tap away.
    const buttons = open
      ? [button("ask", "Go through them here", "primary", "ask", { month: { "@path": "/month" } }),
        button("review", "Open Reconciliation", null, "open_page", { page: "reconcile" })]
      : [button("review", "Open Reconciliation", "primary", "open_page", { page: "reconcile" }),
        button("ask", "Ask about it", null, "ask", { month: { "@path": "/month" } })];
    return card(`statement-${result.statement_id ?? month}`, data, { ids: [], components: [] }, buttons);
  }

  const api = { bill, statement, statementSummary, unsureFields, unsureItems, VERSION, BASIC };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.ndcCards = api;
})(typeof window === "undefined" ? globalThis : window);
