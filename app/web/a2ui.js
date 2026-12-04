// A2UI v1.0 renderer (https://a2ui.org/specification/v1.0-a2ui/) for the basic-catalog components the chat's
// answers use: Text, Column, Row, List, Button. The agent sends data, never HTML: every value goes in as textContent,
// an unknown component draws nothing, and a Button only reports an A2UI `action` message to the page.
//
//   const node = A2UI.render(message, { onAction, text, fold })
//     message   {"version": "1.0", "createSurface": {...}} (app/summarizer/a2ui.py)
//     onAction  gets {"version": "1.0", "action": {name, surfaceId, sourceComponentId, timestamp, context}}
//     text      (node, value, meta) fills a Text node; the default sets textContent
//     fold      (title, open, ...children) draws a section with @metadata.disclosure; the default is <details>
(() => {
  const VERSION = "1.0";
  const BASIC = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json";
  const MAX_DEPTH = 24;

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

  function render(message, host = {}) {
    const surface = message?.version === VERSION ? message.createSurface : null;
    if (!surface || !Array.isArray(surface.components)) return null;
    if (surface.catalogId && surface.catalogId !== BASIC) return null;  // only the basic catalog is known here
    const byId = new Map(surface.components.map((c) => [c.id, c]));
    const data = surface.dataModel ?? {};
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
          node = make(answer ? "p" : "span", answer ? "answer-text" : comp.variant === "caption" ? "a2ui-caption" : "");
          if (answer && meta.tone === "muted") node.classList.add("cant-see");
          if (meta.numeric) node.classList.add("figure");
          text(node, String(read(comp.text, scope)), meta);
          break;
        }
        case "Column":
        case "Row": {
          const children = Array.isArray(comp.children) ? kids(comp.children) : [];
          if (comp.component === "Column" && meta.disclosure) {
            node = fold(String(meta.disclosure.title ?? ""), Boolean(meta.disclosure.open), ...children);
          } else {
            node = make("div", comp.component === "Row" ? "a2ui-row" : "a2ui-column");
            node.append(...children);
          }
          break;
        }
        case "List": {
          node = make(meta.ordered ? "ol" : "ul", meta.ordered ? "" : "a2ui-list");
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
            const li = make("li");
            li.append(child);
            node.append(li);
          }
          break;
        }
        case "Button": {
          const look = comp.variant === "primary" ? "btn primary sm" : comp.variant === "borderless" ? "btn ghost sm" : "btn outline sm";
          node = make("button", look);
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
                timestamp: new Date().toISOString(), context } });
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
      return node;
    }

    const root = build("root", data, 0);
    if (root) root.dataset.surfaceId = surface.surfaceId;
    return root;
  }

  window.A2UI = { render, pointer, VERSION, BASIC };
})();
