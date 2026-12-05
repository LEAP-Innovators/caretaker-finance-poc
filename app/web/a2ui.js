// A2UI v1.0 renderer (https://a2ui.org/specification/v1.0-a2ui/) for the basic-catalog components the chat uses: Text,
// Column, Row, List, Button (answers, app/summarizer/a2ui.py) and Card, ChoicePicker (the bill and statement cards,
// app/web/cards.js). The agent sends data, never HTML: every value goes in as textContent, an unknown component draws
// nothing, and a Button only reports an A2UI `action` message to the page. A ChoicePicker writes the picked value
// into the surface's data model, so a Button's action context carries it (root.a2uiData is that data model).
//
//   const node = A2UI.render(message, { onAction, text, fold })
//     message   {"version": "1.0", "createSurface": {...}} (app/summarizer/a2ui.py)
//     onAction  gets {"version": "1.0", "action": {name, surfaceId, sourceComponentId, timestamp, context}} and the
//               button that was clicked (this page's own extra, so it can say what happened beside it)
//     text      (node, value, meta) fills a Text node; the default sets textContent
//     fold      (title, open, ...children) draws a section with @metadata.disclosure; the default is <details>
(() => {
  const VERSION = "1.0";
  const BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json";
  const MAX_DEPTH = 24;
  // @metadata.style hints and the look each takes here (anything else: no class).
  const STYLE = {
    head: "rc-head", heading: "rc-heading", fields: "rc-fields", actions: "rc-actions", picks: "rc-picks", pick: "rc-pick",
    eyebrow: "rc-eyebrow", figure: "rc-figure mono", "pick-title": "rc-pick-title", "pick-name": "rc-pick-name",
    "pick-amount": "mono rc-pick-amount", note: "rc-note",
    // the picture beside an answer (app/summarizer/a2ui.py _summary)
    tiles: "sum-tiles", tile: "sum-tile", "tile-label": "sum-tile-label", "tile-value": "sum-tile-value mono",
    bars: "sum-bars", bar: "sum-bar", "bar-head": "sum-bar-head", meter: "sum-meter", flag: "sum-flag", links: "rc-actions sum-links",
    "flag-actions": "sum-flag-actions",
  };
  const TONES = new Set(["accent", "warning", "positive", "muted"]);

  // JSON Pointer (RFC 6901) into the data model, or into one template item for a relative path.
  function pointer(data, path) {
    let value = data;
    for (const raw of String(path).split("/").filter(Boolean)) {
      const part = raw.replace(/~1/g, "/").replace(/~0/g, "~");
      if (value == null || typeof value !== "object" || !Object.hasOwn(value, part)) return undefined;
      value = value[part];
    }
    return value;
  }

  // Writes a picked value at a data path (absolute, or relative to one template item).
  function put(data, scope, path, value) {
    const parts = String(path).split("/").filter(Boolean).map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
    let target = String(path).startsWith("/") ? data : scope;
    for (const part of parts.slice(0, -1)) {
      if (target == null || typeof target !== "object" || !Object.hasOwn(target, part)) return;
      target = target[part];
    }
    if (target && typeof target === "object" && parts.length) target[parts.at(-1)] = value;
  }

  function render(message, host = {}) {
    const surface = message?.version === VERSION ? message.createSurface : null;
    if (!surface || !Array.isArray(surface.components)) return null;
    if (surface.catalogId && surface.catalogId !== BASIC) return null;  // only the basic catalog is known here
    const byId = new Map(surface.components.map((c) => [c.id, c]));
    const data = JSON.parse(JSON.stringify(surface.dataModel ?? {}));  // the surface's own copy: pickers write into it
    const text = host.text ?? ((node, value) => { node.textContent = value; });
    const fold = host.fold ?? ((title, open, ...children) => {
      const node = document.createElement("details");
      node.open = open;
      const summary = document.createElement("summary");
      summary.textContent = title;
      node.append(summary, ...children);
      return node;
    });

    const read = (value, scope) => {
      if (value == null) return "";
      if (typeof value !== "object") return String(value);
      if (typeof value["@path"] === "string") {
        const path = value["@path"];
        const found = path.startsWith("/") ? pointer(data, path) : pointer(scope, path);
        return found == null ? "" : found;
      }
      return "";  // function calls are not needed by these answers
    };
    const make = (tag, className) => {
      const node = document.createElement(tag);
      if (className) node.className = className;
      return node;
    };

    function build(id, scope, depth) {
      const comp = byId.get(id);
      if (!comp || depth > MAX_DEPTH) return null;
      const meta = comp["@metadata"] ?? {};
      const kids = (ids) => ids.map((child) => build(child, scope, depth + 1)).filter(Boolean);
      let node = null;
      switch (comp.component) {
        case "Text": {
          const answer = meta.role === "answer";
          const tag = answer || meta.style === "note" || meta.style === "pick-title" ? "p"
            : meta.style === "field-name" ? "dt" : meta.style === "field-value" ? "dd" : "span";
          node = make(tag, answer ? "answer-text" : STYLE[meta.style] ?? (comp.variant === "caption" && !meta.style ? "a2ui-caption" : ""));
          if (meta.style === "badge") node.className = `rc-badge ${TONES.has(meta.tone) ? meta.tone : "accent"}`;
          if (meta.style === "note") node.setAttribute("role", "status");
          if (answer && meta.tone === "muted") node.classList.add("cant-see");
          if (meta.numeric) node.classList.add("figure");
          if (meta.style === "field-value" && scope?.mono) node.classList.add("mono");
          text(node, String(read(comp.text, scope)), meta);
          break;
        }
        case "Card": {
          node = make("section", "result-card");
          const child = build(comp.child, scope, depth + 1);
          if (child) node.append(...(child.classList.contains("a2ui-column") ? child.childNodes : [child]));
          break;
        }
        case "ChoicePicker": {
          node = make("select", "control sm");
          const chosen = read(comp.value, scope);
          const current = Array.isArray(chosen) ? chosen[0] ?? "" : String(chosen ?? "");
          const options = Array.isArray(comp.options) ? comp.options : read(comp.options, scope);
          const blank = make("option");
          blank.value = "";
          blank.textContent = String(meta.placeholder ?? "");
          node.append(blank);
          for (const option of Array.isArray(options) ? options : []) {
            const item = make("option");
            item.value = String(option.value ?? "");
            item.textContent = String(read(option.label, scope));
            item.selected = item.value === current;
            node.append(item);
          }
          node.setAttribute("aria-label", String(read(comp.label, scope)));
          const path = comp.value?.["@path"];
          node.addEventListener("change", () => {
            node.classList.remove("invalid");
            if (typeof path === "string") put(data, scope, path, node.value ? [node.value] : []);
          });
          break;
        }
        case "Column":
        case "Row": {
          const children = Array.isArray(comp.children) ? kids(comp.children) : [];
          if (comp.component === "Column" && meta.disclosure) {
            node = fold(String(meta.disclosure.title ?? ""), Boolean(meta.disclosure.open), ...children);
          } else {
            node = make("div", STYLE[meta.style] ?? (comp.component === "Row" ? "a2ui-row" : "a2ui-column"));
            node.append(...children);
            if (meta.style === "meter") {  // a bar: how full comes from @metadata.fill (0 to 1); the figure is beside it
              const fill = Math.min(1, Math.max(0, Number(read(meta.fill, scope)) || 0));
              node.style.setProperty("--fill", String(fill));
              node.setAttribute("aria-hidden", "true");
            }
          }
          break;
        }
        case "List": {
          const fields = meta.style === "fields";
          const plain = fields || meta.style === "plain" || Object.hasOwn(STYLE, meta.style ?? "");
          node = make(fields ? "dl" : plain ? "div" : meta.ordered ? "ol" : "ul",
            fields ? "rc-fields" : plain ? (meta.style === "plain" ? "a2ui-plain" : STYLE[meta.style]) : meta.ordered ? "" : "a2ui-list");
          const spec = comp.children;
          const items = [];
          if (Array.isArray(spec)) {
            for (const child of kids(spec)) items.push(child);
          } else if (spec && typeof spec === "object") {
            const list = spec.path?.startsWith("/") ? pointer(data, spec.path) : pointer(scope, spec.path);
            for (const item of Array.isArray(list) ? list : []) {
              const child = build(spec.componentId, item, depth + 1);
              if (child) items.push(child);
            }
          }
          for (const child of items) {
            const li = make(plain ? "div" : "li");
            if (plain) li.append(...(child.classList.contains("a2ui-column") ? child.childNodes : [child]));
            else li.append(child);
            node.append(li);
          }
          break;
        }
        case "Button": {
          const size = meta.size === "regular" ? "" : " sm";
          const look = comp.variant === "primary" ? "btn primary" : comp.variant === "borderless" ? "btn ghost" : "btn outline";
          node = make("button", look + size);
          node.type = "button";
          const label = byId.get(comp.child);
          node.textContent = label?.component === "Text" ? String(read(label.text, scope)) : "";
          const event = comp.action?.event;
          if (event?.name) {
            node.addEventListener("click", () => {
              const context = {};
              for (const [key, value] of Object.entries(event.context ?? {})) context[key] = read(value, scope);
              host.onAction?.({ version: VERSION, action: {
                name: event.name, surfaceId: surface.surfaceId, sourceComponentId: comp.id,
                timestamp: new Date().toISOString(), context } }, node);  // node: the button, for the page's own feedback
            });
          }
          break;
        }
        default:
          return null;  // not in the basic-catalog set this page draws
      }
      if (node && typeof comp.weight === "number") { node.style.flex = String(comp.weight); node.style.minWidth = "0"; }
      const label = comp["@accessibility"];
      if (node && label?.label) node.setAttribute("aria-label", String(label.label));
      if (node && typeof meta.part === "string") node.dataset.part = meta.part;
      return node;
    }

    const root = build("root", data, 0);
    if (root) {
      root.dataset.surfaceId = surface.surfaceId;
      Object.defineProperty(root, "a2uiData", { value: data });
    }
    return root;
  }

  window.A2UI = { render, pointer, VERSION, BASIC };
})();
