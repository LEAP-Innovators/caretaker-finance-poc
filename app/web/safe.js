// SAFE: the Policies page. Ask the policies (a short answer that cites its sections), add a policy (company policy
// for those who manage it, else one's own), see where one's own policy differs from company policy, and the list.
// Every call goes through app.api as the picked resident's staff member (app/access.py), like every page.
(() => {
  // SAFE is an internal admin tool: anyone with SAFE access adds policies for everyone. Until the app has its own
  // sign-in, this page acts as the admin (s_1 in app/access.json); staff ask the policies through the chat.
  const ADMIN = "s_1";
  const asAdmin = (options = {}) => ({...options, headers: {...(options.headers || {}), "X-Caller": ADMIN}});
  const {el} = window.app;
  const api = (path, options) => window.app.api(path, asAdmin(options));
  const node = (tag, cls, ...children) => el(tag, {className: cls}, ...children);
  const root = document.querySelector("#policies-root");
  if (!root) return;
  const messages = {
    file_type: "Choose a PDF, Markdown (.md) or text (.txt) file.",
    file_empty: "The file is empty.",
    file_too_large: "Choose a file under 10 MB.",
    not_allowed: "You need SAFE access to add or remove policies.",
    document_not_found: "That policy is no longer here.",
    question_needed: "Type a question first.",
    workflow_too_slow: "Reading is taking longer than usual. The policy will show as ready when it is done.",
  };
  const said = (error, fallback) => error?.reason?.message || messages[error?.reason?.reason] || messages[error?.reason] || fallback;
  const dateFormat = new Intl.DateTimeFormat("en-US", {month: "short", day: "numeric", year: "numeric"});
  const when = iso => iso ? dateFormat.format(new Date(iso)) : "";

  // ---- Ask
  const question = el("input", {type: "text", className: "control", id: "policy-question", maxLength: 500,
    placeholder: "Can we buy a gift from a resident's funds?", autocomplete: "off"});
  const askButton = node("button", "btn primary", "Ask");
  askButton.type = "submit";
  const answer = node("div", "policy-answer");
  answer.setAttribute("aria-live", "polite");
  const askForm = node("form", "card policy-ask",
    node("div", "section-head", node("p", "eyebrow", "Ask the policies"),
      node("h2", "title", "Get an answer with its source")),
    node("div", "policy-ask-row", node("label", "visually-hidden", "Question"), question, askButton), answer);
  askForm.querySelector("label").htmlFor = "policy-question";
  askForm.noValidate = true;

  function sourceItem(source) {
    const scope = source.scope === "company" ? node("span", "badge accent", "Company policy") : node("span", "badge info", "Your own policy");
    const quote = node("details", "policy-source",
      node("summary", "", node("span", "policy-cite", `[${source.n}] ${source.cite}`), scope),
      node("p", "body-sm", source.quote),
      node("p", "body-sm secondary", source.title !== source.ref ? source.title : "",
        source.found === "linked" && source.links?.length ? ` · Linked through: ${source.links.filter(l => l !== "general").slice(0, 3).join(", ")}` : ""));
    const open = node("button", "btn ghost sm", "Open policy");
    open.type = "button";
    open.onclick = () => openFile(source.document_id, open);
    quote.append(open);
    return quote;
  }

  function clashItem(clash) {
    return node("div", "card warm notice policy-clash",
      node("span", "badge warning dot", "Differs from company policy"),
      node("div", "policy-clash-text",
        node("p", "body-sm", node("strong", "", "Your policy: "), `“${clash.user_statement}” (${clash.user_document})`),
        node("p", "body-sm", node("strong", "", `Company policy, ${clash.company_document} ${clash.company_ref}: `), `“${clash.company_statement}”`),
        node("p", "body-sm secondary", `${clash.why} The company policy applies.`)));
  }

  askForm.onsubmit = async event => {
    event.preventDefault();
    const text = question.value.trim();
    if (!text) { answer.replaceChildren(node("p", "body-sm", messages.question_needed)); question.focus(); return; }
    askButton.disabled = true;
    answer.replaceChildren(node("p", "body-sm secondary", "Looking through the policies…"));
    try {
      const body = await api("/safe/ask", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({question: text})});
      const parts = [node("p", "policy-answer-text", body.answer)];
      if (body.sources.length) parts.push(node("div", "policy-sources", ...body.sources.map(sourceItem)));
      parts.push(...body.conflicts.map(clashItem));
      answer.replaceChildren(...parts);
    } catch (error) {
      answer.replaceChildren(node("p", "body-sm", said(error, "Could not answer right now. Try again.")));
    } finally {
      askButton.disabled = false;
    }
  };

  // ---- Add a policy
  const file = el("input", {type: "file", id: "policy-file", accept: ".pdf,.md,.markdown,.txt,application/pdf,text/markdown,text/plain"});
  const fileName = node("span", "title", "Choose a policy file");
  const drop = node("label", "drop",
    file, node("span", "drop-icon", el("span", {ariaHidden: "true", textContent: "+"})),
    node("span", "drop-text", fileName, node("span", "body-sm secondary", "PDF, Markdown or text, up to 10 MB.")));
  const title = el("input", {type: "text", className: "control", id: "policy-title", maxLength: 160, placeholder: "For example: Our petty cash rules"});
  const scope = el("select", {className: "control", id: "policy-scope"});
  const addButton = node("button", "btn primary", "Add policy");
  addButton.type = "submit";
  const addStatus = node("p", "body-sm status");
  addStatus.setAttribute("role", "status");
  const titleField = node("label", "field", "Name (optional)", title);
  const scopeField = node("label", "field", "Applies to", scope);
  const addForm = node("form", "card policy-add",
    node("div", "section-head", node("p", "eyebrow", "Add a policy"),
      node("h2", "title", "Upload a policy document"),
      node("p", "subtitle", "SAFE reads it, finds its rules and checks your own policies against company policy.")),
    drop, node("div", "policy-add-row", titleField, scopeField), node("div", "card-foot", addStatus, addButton));
  addForm.noValidate = true;
  file.onchange = () => { fileName.textContent = file.files[0]?.name || "Choose a policy file"; addStatus.textContent = ""; };

  addForm.onsubmit = async event => {
    event.preventDefault();
    const chosen = file.files[0];
    if (!chosen) { addStatus.textContent = "Choose a file first."; file.focus(); return; }
    const data = new FormData();
    data.append("file", chosen);
    data.append("title", title.value.trim());
    data.append("scope", scope.value);
    addButton.disabled = true;
    addStatus.textContent = "Reading the policy: finding its rules and checking it against company policy…";
    try {
      const doc = await api("/safe/documents", {method: "POST", body: data});
      if (doc.status === "failed") addStatus.textContent = `Could not read “${doc.title}”: ${doc.failure}`;
      else if (doc.status === "reading") addStatus.textContent = messages.workflow_too_slow;
      else addStatus.textContent = (doc.again ? `“${doc.title}” is already here: ` : `Added “${doc.title}”: `)
        + `${doc.sections} ${doc.sections === 1 ? "section" : "sections"}, ${doc.rules} ${doc.rules === 1 ? "rule" : "rules"}`
        + (doc.conflicts ? `. ${doc.conflicts} ${doc.conflicts === 1 ? "differs" : "differ"} from company policy (shown below).` : ".");
      addForm.reset();
      fileName.textContent = "Choose a policy file";
      await load();
    } catch (error) {
      addStatus.textContent = said(error, "Could not add the policy. Try again.");
    } finally {
      addButton.disabled = false;
    }
  };

  // ---- Lists
  const clashes = node("section", "stack policy-clashes");
  const list = node("div", "policy-list");
  const listCard = node("section", "card",
    node("div", "card-head", node("div", "section-head", node("p", "eyebrow", "In SAFE"), node("h2", "title", "Policies"))), list);

  async function openFile(id, button) {
    // The file needs the caller header, so it is fetched and shown from memory (a plain link cannot send it).
    if (button) button.disabled = true;
    try {
      const url = URL.createObjectURL(await window.app.file(`safe/documents/${encodeURIComponent(id)}/file`, asAdmin()));
      window.open(url, "_blank", "noopener");
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch {
      if (button) button.textContent = "Could not open";
    } finally {
      if (button) button.disabled = false;
    }
  }

  function statusBadge(doc) {
    if (doc.status === "ready") return node("span", "badge positive", "Ready");
    if (doc.status === "reading") return node("span", "badge info dot", "Reading");
    return node("span", "badge negative", "Could not read");
  }

  function row(doc, mine) {
    const sections = node("div", "policy-sections");
    const details = node("details", "policy-row",
      node("summary", "",
        node("span", "policy-row-title", node("span", "title", doc.title),
          node("span", "body-sm secondary",
            `${doc.scope === "company" ? "Company policy" : "Your own policy"} · ${doc.sections} sections · ${doc.rules} rules`
            + (doc.conflicts ? ` · ${doc.conflicts} ${doc.conflicts === 1 ? "differs" : "differ"} from company policy` : "") + ` · added ${when(doc.uploaded_at)}`)),
        statusBadge(doc)),
      sections);
    let loaded = false;
    details.ontoggle = async () => {
      if (!details.open || loaded) return;
      loaded = true;
      sections.replaceChildren(node("p", "body-sm secondary", "Loading…"));
      try {
        const full = await api(`/safe/documents/${encodeURIComponent(doc.id)}`);
        sections.replaceChildren(...full.sections.map(s => node("details", "rule",
          node("summary", "", s.title === s.ref ? s.ref : `${s.ref} · ${s.title}`),
          node("p", "", s.text))));
        if (doc.failure) sections.prepend(node("p", "body-sm", doc.failure));
      } catch (error) {
        loaded = false;
        sections.replaceChildren(node("p", "body-sm", said(error, "Could not load this policy.")));
      }
    };
    const actions = node("div", "policy-actions");
    if (doc.source) actions.append(el("a", {className: "btn ghost sm", href: doc.source, target: "_blank", rel: "noopener", textContent: "Published source"}));
    const open = node("button", "btn ghost sm", "Open file");
    open.type = "button";
    open.onclick = () => openFile(doc.id, open);
    actions.append(open);
    if (mine) {
      const remove = node("button", "btn ghost sm", "Remove");
      remove.type = "button";
      let armed = null;
      remove.onclick = async () => {
        if (!armed) {
          remove.textContent = "Remove for good?";
          armed = setTimeout(() => { armed = null; remove.textContent = "Remove"; }, 4000);
          return;
        }
        clearTimeout(armed);
        remove.disabled = true;
        try { await api(`/safe/documents/${encodeURIComponent(doc.id)}`, {method: "DELETE"}); await load(); }
        catch (error) { remove.disabled = false; remove.textContent = said(error, "Could not remove"); }
      };
      actions.append(remove);
    }
    details.append(actions);
    return details;
  }

  let version = 0;
  async function load() {
    const id = ++version;
    list.replaceChildren(node("p", "body-sm secondary", "Loading policies…"));
    try {
      const [docs, found] = await Promise.all([api("/safe/documents"), api("/safe/conflicts")]);
      if (id !== version) return;
      const me = ADMIN;
      scope.replaceChildren(
        ...(docs.may.upload_company ? [el("option", {value: "company", textContent: "Everyone (company policy)"})] : []),
        ...(docs.may.upload_own ? [el("option", {value: "user", textContent: "Only me (my own policy)"})] : []));
      addForm.hidden = !docs.may.upload_own && !docs.may.upload_company;
      list.replaceChildren(...docs.documents.map(doc => row(doc, (doc.scope === "user" && doc.owner_id === me) || docs.may.upload_company)));
      if (!docs.documents.length) list.append(node("p", "body-sm secondary", "No policies yet."));
      clashes.replaceChildren(...(found.conflicts.length
        ? [node("h2", "title", "Where your policies differ"), ...found.conflicts.map(clashItem)] : []));
    } catch (error) {
      if (id === version) list.replaceChildren(node("p", "body-sm", said(error, "Could not load the policies.")));
    }
  }

  root.replaceChildren(askForm, addForm, clashes, listCard);
  const shown = () => window.app.shown("policies");
  document.addEventListener("tabshown", event => { if (event.detail === "policies") load(); });
  // The policies are the same whichever resident is picked: a new resident changes nothing here.
})();
