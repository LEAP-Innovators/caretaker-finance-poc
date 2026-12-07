(() => {
  const {el, api, person, money, billLink, uploadFor} = window.app;
  const node = (tag, cls, ...children) => el(tag, {className: cls}, ...children);
  const dateFormat = new Intl.DateTimeFormat("en-US", {month:"short", day:"numeric", timeZone:"UTC"});
  const day = iso => iso ? dateFormat.format(new Date(iso+"T00:00:00Z")) : "";
  const paid = cents => cents == null ? "" : money(Math.abs(cents));
  const importErrors = {
    invalid_month: "Choose the month of these transactions.",
    invalid_statement_format: "Choose a CSV file with one transaction on each row.",
    invalid_statement_columns: "Use these three column headings: date, description, amount.",
    statement_too_large: "Choose a CSV file under 1 MB.",
    statement_too_many_rows: "Use a file with 5,000 transactions or fewer.",
    invalid_statement_date: "Enter each date as year-month-day, for example 2026-11-18.",
    statement_row_outside_month: "A transaction falls outside the selected month. Check the file and month.",
    invalid_statement_amount: "Enter a nonzero amount with up to two decimal places for each transaction.",
    statement_empty: "The file has no transactions. Choose a file with at least one transaction.",
    not_allowed: "You do not have permission to import transactions.",
    person_not_allowed: "Choose a resident you support.",
    workflow_too_slow: "The import is taking longer than usual. Check Reconciliation before trying again.",
    workflows_unavailable: "Transaction import is unavailable right now. Try again shortly.",
  };
  const root = document.querySelector("#reconcile-root");
  root.className = "recon";
  const month = el("input", {type:"month", value:"2026-11", required:true, className:"control"});
  const message = node("p","body-sm secondary");
  message.setAttribute("role","status");
  // Transactions are added in NDC Assist only (like receipts): this page shows a month and its exceptions. How
  // they come in: a CSV file now, the bank itself through Plaid later (shown as coming soon).
  const sources = node("div","recon-sources",
    node("p","body-sm",node("strong","","Add transactions")),
    node("p","body-sm secondary","Upload a CSV with + in NDC Assist: one month, one transaction per row, money out as a negative amount."),
    node("pre","recon-csv mono","date,description,amount\n2026-11-05,KROGER #0417,-5.49"),
    node("p","body-sm secondary","Connect the bank through Plaid ",node("span","badge neutral","Coming soon")));
  const form = node("form","recon-import",node("label","field","Transactions for",month),sources,message);
  const stats = node("div","recon-stats");
  const queue = node("div","recon-queue");
  const count = node("span","badge neutral");
  const evidence = node("div","recon-evidence");
  const ask = node("button","btn outline sm","Ask about this month");
  ask.onclick = () => {
    if (month.reportValidity()) document.dispatchEvent(new CustomEvent("askreconciliation", {detail: month.value}));
  };
  const review = node("section","recon-review",node("header","recon-head",node("h2","title","Exceptions"),count,ask),queue);
  root.replaceChildren(stats,node("div","recon-layout",review,node("aside","recon-side",form,evidence)));
  const types = {choose_match:"Multiple possible receipts",duplicate_bill:"Possible duplicate",missing_receipt:"Missing receipt",
    amount_mismatch:"Amount mismatch",unusual_amount:"Unusual amount",unclear_bill:"Unclear receipt"};
  let version = 0;
  function item(flag) {
    const title = flag.shop || flag.description || types[flag.kind];
    const row = node("details","recon-row");
    row.append(node("summary","recon-summary",
      node("span","recon-label",node("small","secondary",day(flag.line_date || flag.bill_date)),
        node("strong","",title)),node("span","badge warning",types[flag.kind] || "Review"),
      node("b","figure",paid(flag.amount_cents ?? flag.bill_total_cents)),node("span","recon-chevron","⌄")));
    const body = node("div","recon-body",node("p","",flag.detail));
    if (flag.card_line_id) body.append(node("p","body-sm","Transaction · "+flag.description+" · "+day(flag.line_date)+" · "+paid(flag.amount_cents)));
    if (flag.bill_id) body.append(node("p","body-sm","Receipt · "+flag.shop+" · "+day(flag.bill_date)+" · "+paid(flag.bill_total_cents)),billLink(flag,"Open receipt"));
    const feedback = node("p","body-sm");
    feedback.setAttribute("role","status");
    if (flag.kind === "missing_receipt") {
      const button = node("button","btn outline sm","Upload receipt");
      button.onclick = () => uploadFor(flag);
      body.append(button);
    }
    for (const option of flag.options || []) {
      const button = node("button","btn accent sm","Reconcile with this receipt");
      button.onclick = async () => {
        const selected = person();
        button.disabled = true;
        try {
          await api("/reconcile/flags/"+encodeURIComponent(flag.id)+"/choose",{method:"POST",
            headers:{"Content-Type":"application/json"},body:JSON.stringify({bill_id:option.bill_id})});
          if (selected===person()) message.textContent="Transaction reconciled.";
        } catch { if (selected===person()) feedback.textContent="Could not reconcile. Refresh and check the current options."; button.disabled=false; return; }
        await load();
      };
      body.append(node("div","recon-option",node("span","",option.shop+" · "+day(option.bill_date)+" · "+money(option.total_cents)),
        billLink(option,"Open receipt"),button));
    }
    if (flag.kind !== "choose_match") {
      const resolve = node("button","btn accent sm","Reviewed and resolved");
      const hint = flag.kind === "amount_mismatch" ? "Confirm this receipt belongs to this transaction. Both original amounts are kept."
        : flag.kind === "missing_receipt" ? "Close this exception without a receipt. The transaction stays unreconciled."
        : "Confirm you reviewed this receipt and close the exception.";
      resolve.onclick = async () => {
        const selected = person();
        resolve.disabled = true;
        try {
          await api("/reconcile/flags/"+encodeURIComponent(flag.id)+"/resolve",{method:"POST"});
          if (selected===person()) message.textContent="Exception closed.";
          if (row.isConnected) await load();
        } catch {
          feedback.textContent = "Could not close this exception. Refresh the list and check the evidence.";
          resolve.disabled = false;
        }
      };
      body.append(node("p","secondary",hint),resolve);
    }
    body.append(feedback);
    row.append(body);
    return row;
  }
  function metric(label,value,cls) {
    return node("div","recon-metric "+cls,node("span","",label),node("strong","figure",String(value)));
  }
  async function load() {
    const id = ++version;
    stats.replaceChildren(); evidence.replaceChildren(); count.textContent="";
    if (!person()) { queue.replaceChildren(); return; }
    if (!month.value) { queue.replaceChildren(node("p","secondary","Choose a month to see its transactions.")); return; }
    queue.replaceChildren(node("p","secondary","Loading transactions…"));
    try {
      const data = await api("/reconcile/workspace?"+new URLSearchParams({person_id:person(),month:month.value}));
      if (id !== version) return;
      stats.replaceChildren(metric("Transactions",data.lines,""),metric("Reconciled",data.reconciled ?? data.matched,"matched"),
        metric("Exceptions",data.flags.length,"flagged"));
      count.textContent=String(data.flags.length);
      queue.replaceChildren(...data.flags.map(item));
      if (!data.flags.length) queue.append(node("p","secondary",data.lines?"No exceptions this month.":"No transactions for this month yet. Add them with + in NDC Assist."));
      const rules=node("details","recon-resource",node("summary","","Policies"));
      for(const section of data.rules) {
        rules.append(node("details","rule",node("summary","",section.cite+(section.title&&!section.cite.includes(section.title)?" · "+section.title:"")),
          node("p","",section.text)));
      }
      if(!data.rules.length) rules.append(node("p","secondary","No policies yet. Add them on the Policies page."));
      const links=node("details","recon-resource",node("summary","","Linked transactions"));
      links.append(node("p","secondary",data.graph==="available"?data.links.length+(data.links.length===1?" transaction linked to a receipt":" transactions linked to receipts"):
        "Linked transactions are unavailable right now."));
      for(const link of data.links) links.append(billLink({...link,person_id:person()},link.shop+" · "+paid(link.amount_cents)+" · "+day(link.date)));
      evidence.replaceChildren(node("h2","title","Evidence"),rules,links);
    } catch { if(id===version) queue.replaceChildren(node("p","","Could not load these transactions."),el("button",{className:"btn outline sm",onclick:load},"Try again")); }
  }
  form.onsubmit=event=>{ event.preventDefault(); load(); };
  // Loaded when the tab is on screen (by a click, the arrow keys or another part sending the person here), so a
  // hidden tab never shows old figures and costs nothing while it is away.
  const shown = () => app.shown("reconcile");
  function reset(){message.textContent="";if(shown()) load();}
  month.onchange=reset;
  document.addEventListener("showmonth",event=>{ if(event.detail.page==="reconcile" && event.detail.month!==month.value) { month.value=event.detail.month; reset(); } });
  document.addEventListener("personchange",reset);
  // The Assist chat imports transactions too: it says the same words when one is refused, and this tab catches up.
  app.statementMessage = error => importErrors[error.reason] || "We could not import these transactions. Check the file and try again.";
  document.addEventListener("statementimported",event=>{ if(event.detail.person_id===person()) { month.value=event.detail.month; if(shown()) load(); } });
  document.addEventListener("billsaved",()=>{ if(shown()) load(); });
  document.addEventListener("flagchanged",()=>{ if(shown()) load(); });  // a flag handled in the chat
  document.addEventListener("tabshown",event=>{ if(event.detail==="reconcile") load(); });
})();
