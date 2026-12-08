// Changes to a bill card, typed in the chat before it is saved ("change the total to $52.73", "the date is Nov 15",
// "shop is Target", "GV Snack Mix is groceries", "all items are household"). Words in, a list of changes out; nothing
// here calls the server or a model, so the same words always make the same change, and a person still taps Save.
//   parse(text, draft, categories)   {fields: [{field, value}], items: [{index, category}], unclear: text | null}
//   apply(draft, changes)            a new draft with the changes in, those fields no longer marked to check
//   asksForChange(text)              the words read as a change ("change …", "set …"), even if none was understood
(function (root) {
  const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
  const MONTH = String.raw`(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?`;
  // A whole amount only: "$52.735" or "52,7" is not read as $52.73 or $52 (the change is not understood instead).
  const AMOUNT = String.raw`\$?\s*(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?!\d|[.,]\d)`;
  // Between a field and its value only small words ("the total is $5", "tax should be 2.26"), so "paid by card on Nov 15"
  // never reads 15 as an amount.
  const GAP = String.raw`[\s:=]*(?:(?:is|was|to|of|should|be|now|actually|amount)\b[\s:=]*)*`;
  // Words people use for a category, longest first, so "personal care" wins over "care".
  const SAY = [
    ["personal care", "personal care"], ["toiletries", "personal care"], ["haircut", "personal care"],
    ["groceries", "groceries"], ["grocery", "groceries"], ["food", "groceries"], ["snacks", "groceries"],
    ["pharmacy", "pharmacy"], ["medicine", "pharmacy"], ["prescription", "pharmacy"], ["meds", "pharmacy"],
    ["medical", "medical"], ["doctor", "medical"], ["clinic", "medical"],
    ["household", "household"], ["cleaning", "household"],
    ["clothing", "clothing"], ["clothes", "clothing"],
    ["transport", "transport"], ["transportation", "transport"], ["travel", "transport"], ["fuel", "transport"], ["gas", "transport"],
    ["utilities", "utilities"], ["utility", "utilities"], ["phone bill", "utilities"],
    ["other", "other"],
  ].sort((a, b) => b[0].length - a[0].length);
  const FILLER = new Set(["the", "a", "an", "to", "is", "are", "be", "as", "it", "its", "this", "that", "should", "was", "for",
    "item", "items", "change", "set", "make", "move", "put", "mark", "category", "into", "under", "and", "please", "of", "in"]);
  const ASK = /^\s*(?:please\s+)?(?:change|set|make|fix|update|edit|correct|move|put|mark|the\s+(?:total|amount|date|shop|store|tax))\b/i;

  const QUESTION = /\?\s*$|^\s*(?:how|what|why|when|where|which|who|whose|can|could|would|does|did|do|is|are|was|were|show|list|tell|give|find|summari[sz]e|explain)\b/i;
  const words = (text) => String(text ?? "").toLowerCase().match(/[a-z0-9]+/g) ?? [];
  const cents = (text) => Math.round(Number(text.replace(/,/g, "")) * 100);
  const iso = (y, m, d) => {
    const when = new Date(Date.UTC(y, m - 1, d));
    if (when.getUTCFullYear() !== y || when.getUTCMonth() !== m - 1 || when.getUTCDate() !== d) return null;
    return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  };
  const year = (text, fallback) => {
    if (!text) return fallback;
    const y = Number(text);
    return text.length === 2 ? 2000 + y : y;
  };

  // A date in the words: 2026-11-15, 11/15(/2026), Nov 15(, 2026), 15 Nov(ember)( 2026). The year defaults to the bill's.
  function findDate(text, fallbackYear) {
    let m = text.match(/\b(\d{4})-(\d{1,2})-(\d{1,2})\b/);
    if (m) return iso(Number(m[1]), Number(m[2]), Number(m[3]));
    m = text.match(/\b(\d{1,2})\/(\d{1,2})(?:\/(\d{2}|\d{4}))?\b/);
    if (m) return iso(year(m[3], fallbackYear), Number(m[1]), Number(m[2]));
    m = text.match(new RegExp(String.raw`\b${MONTH}\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?`, "i"));
    if (m) return iso(year(m[3], fallbackYear), MONTHS.indexOf(m[1].slice(0, 3).toLowerCase()) + 1, Number(m[2]));
    m = text.match(new RegExp(String.raw`\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?${MONTH}(?:,?\s+(\d{4}))?`, "i"));
    if (m) return iso(year(m[3], fallbackYear), MONTHS.indexOf(m[2].slice(0, 3).toLowerCase()) + 1, Number(m[1]));
    return null;
  }

  function findCategory(text, allowed) {
    const lower = ` ${String(text).toLowerCase().replace(/[^a-z0-9]+/g, " ")} `;
    for (const [said, category] of SAY) {
      if (lower.includes(` ${said} `) && (!allowed.length || allowed.includes(category))) return { said, category };
    }
    return null;
  }

  // Which items the words name: "all"/"every" is every item; otherwise the items sharing the most words with them.
  function findItems(text, draft, said) {
    const items = draft.items ?? [];
    if (/\b(all|every|everything|each)\b/i.test(text)) return items.map((_, index) => index);
    const mine = new Set(words(text).filter((w) => !FILLER.has(w) && !words(said).includes(w)));
    let best = 0;
    let found = [];
    items.forEach((item, index) => {
      const score = words(item.description).filter((w) => w.length > 1 && mine.has(w)).length;
      if (score > best) { best = score; found = [index]; } else if (score && score === best) found.push(index);
    });
    if (found.length) return found;
    const unsure = items.map((item, index) => ({ item, index })).filter(({ item }) => !item.category || item.needs_check);
    return unsure.length === 1 ? [unsure[0].index] : [];
  }

  function clause(text, draft, allowed, out) {
    const billYear = Number(String(draft.bill_date ?? "").slice(0, 4)) || new Date().getUTCFullYear();
    let m;
    if ((m = text.match(new RegExp(String.raw`\btax(?:es)?\b${GAP}${AMOUNT}`, "i")))) {
      out.fields.push({ field: "tax_cents", value: cents(m[1]) });
      return true;
    }
    if ((m = text.match(new RegExp(String.raw`\b(?:total|amount|cost|came\s+to)\b${GAP}${AMOUNT}`, "i")))) {
      out.fields.push({ field: "total_cents", value: cents(m[1]) });
      return true;
    }
    if ((m = text.match(/\b(?:shop|store|merchant)(?:\s+name)?\b(?:\s+(?:is|was|to|should\s+be|as))?\s*[:=]?\s*(.+)$/i))
      || (m = text.match(/\b(?:it'?s|it\s+is|it\s+was|this\s+is|this\s+was|bought|bill\s+is)\s+(?:from|at)\s+(.+)$/i))) {
      const shop = m[1].replace(/^["'“]|["'”.!]+$/g, "").trim();
      if (shop && shop.length <= 80) {
        out.fields.push({ field: "shop", value: shop[0].toUpperCase() + shop.slice(1) });
        return true;
      }
    }
    const when = findDate(text, billYear);
    if (when && (/\b(date|dated|day|on|was|is)\b/i.test(text) || !findCategory(text, allowed))) {
      out.fields.push({ field: "bill_date", value: when });
      return true;
    }
    const picked = findCategory(text, allowed);
    if (picked) {
      const found = findItems(text, draft, picked.said);
      if (!found.length) {
        const name = (draft.items ?? []).find((item) => !item.category || item.needs_check)?.description
          ?? draft.items?.[0]?.description ?? "the item";
        out.unclear = `Which item should be ${picked.category}? For example: "${name} is ${picked.category}".`;
        return true;
      }
      for (const index of found) out.items.push({ index, category: picked.category });
      return true;
    }
    if ((m = text.match(new RegExp(String.raw`^\s*(?:it\s+was\s+|it'?s\s+)?\$(\d+(?:\.\d{1,2})?)\s*$`, "i")))) {
      out.fields.push({ field: "total_cents", value: cents(m[1]) });
      return true;
    }
    return false;
  }

  function parse(text, draft, categories = []) {
    const out = { fields: [], items: [], unclear: null };
    if (QUESTION.test(String(text ?? "")) && !ASK.test(String(text ?? ""))) return out;  // a question goes to the questions
    // Split into clauses, keeping what split them: a merchant's name may hold "and" or a comma ("Barnes and Noble",
    // "Bed Bath and Beyond"), so the clauses after a merchant name that are no change of their own stay in the name.
    const pieces = String(text ?? "").split(/(\s*(?:;|,\s+(?!\d{4}\b)|\.\s+(?=[a-z])|\band\b|\balso\b)\s*)/i);
    const understood = (words) => clause(words, draft ?? {}, categories, { fields: [], items: [], unclear: null });
    for (let i = 0; i < pieces.length; i += 2) {
      let part = pieces[i];
      if (!part.trim()) continue;
      const alone = { fields: [], items: [], unclear: null };
      if (clause(part, draft ?? {}, categories, alone) && alone.fields.some((change) => change.field === "shop")) {
        while (i + 2 < pieces.length && pieces[i + 2].trim() && !understood(pieces[i + 2])) {
          part += pieces[i + 1] + pieces[i + 2];
          i += 2;
        }
      }
      clause(part, draft ?? {}, categories, out);
    }
    // The last word on a field or an item wins.
    const fields = new Map(out.fields.map((change) => [change.field, change]));
    const items = new Map(out.items.map((change) => [change.index, change]));
    return { fields: [...fields.values()], items: [...items.values()], unclear: out.unclear };
  }

  function apply(draft, changes) {
    const next = JSON.parse(JSON.stringify(draft));
    const done = new Set((changes.fields ?? []).map((change) => change.field));
    for (const change of changes.fields ?? []) next[change.field] = change.value;
    next.needs_check = (next.needs_check ?? []).filter((key) => !done.has(key));
    for (const change of changes.items ?? []) {
      const item = next.items?.[change.index];
      if (item) { item.category = change.category; item.needs_check = false; }
    }
    return next;
  }

  // The categories a person picked on a card, as item changes. A picker starts on the model's guess, so a pick still
  // on that guess is not a person's check: the item stays marked for review when the card is changed or reopened.
  const picked = (picks, draft) => (picks ?? [])
    .filter((pick) => pick.category?.length && pick.category[0] !== draft?.items?.[pick.index]?.category)
    .map((pick) => ({ index: pick.index, category: pick.category[0] }));

  const api = { parse, apply, picked, asksForChange: (text) => ASK.test(String(text ?? "")) };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.billChanges = api;
})(typeof window === "undefined" ? globalThis : window);
