(() => {
  const {el, api, person, money, billLink, uploadFor} = window.app;
  const node = (tag, cls, ...children) => el(tag, {className: cls}, ...children);
  const dateFormat = new Intl.DateTimeFormat("en-US", {month:"short", day:"numeric", timeZone:"UTC"});
  const day = iso => iso ? dateFormat.format(new Date(iso+"T00:00:00Z")) : "";
  const paid = cents => cents == null ? "" : money(Math.abs(cents));
  const importErrors = {
    invalid_month: "Choose the month shown on the statement.",
    invalid_statement_format: "Choose a CSV file with one payment on each row.",
    invalid_statement_columns: "Use these three column headings: date, description, amount.",
    statement_too_large: "Choose a CSV file under 1 MB.",
    statement_too_many_rows: "Use a statement with 5,000 rows or fewer.",
    invalid_statement_date: "Enter each date as year-month-day, for example 2026-11-18.",
    statement_row_outside_month: "A payment falls outside the selected month. Check the file and month.",
    invalid_statement_amount: "Enter a nonzero amount with up to two decimal places for each payment.",
    statement_empty: "The file has no payments. Choose a statement with at least one payment.",
    not_allowed: "You do not have permission to import statements.",
    person_not_allowed: "Choose a resident you support.",
    workflow_too_slow: "The import is taking longer than usual. Check the statement before trying again.",
    workflows_unavailable: "Statement import is unavailable right now. Try again shortly.",
  };
  const root = document.querySelector("#reconcile-root");
  root.className = "recon";
  const month = el("input", {type:"month", value:"2026-11", required:true, className:"control"});
  const file = el("input", {type:"file", accept:".csv,text/csv", required:true});
  const submit = node("button","btn accent","Import statement");
  const message = node("p","body-sm secondary");
  message.setAttribute("role","status");
  const form = node("form","recon-import",node("h2","title","Statement import"),
    node("label","field","Statement month",month), node("label","field","Card statement · CSV",file), submit,message);
  const stats = node("div","recon-stats");
  const queue = node("div","recon-queue");
  const count = node("span","badge neutral");
  const evidence = node("div","recon-evidence");
  const ask = node("button","btn outline sm","Ask about this month");
  ask.onclick = () => {
    if (month.reportValidity()) document.dispatchEvent(new CustomEvent("askreconciliation", {detail: month.value}));
  };
  const review = node("section","recon-review",node("header","recon-head",node("h2","title","Review queue"),count,ask),queue);
  root.replaceChildren(stats,node("div","recon-layout",review,node("aside","recon-side",form,evidence)));
  const types = {choose_match:"Choose a bill",duplicate_bill:"Possible copy",missing_receipt:"Missing receipt",
    amount_mismatch:"Amount differs",unusual_amount:"Unusual amount"};
  let version = 0;
  function item(flag) {
    const title = flag.shop || flag.description || types[flag.kind];
    const row = node("details","recon-row");
    row.append(node("summary","recon-summary",
      node("span","recon-label",node("small","secondary",day(flag.line_date || flag.bill_date)),
        node("strong","",title)),node("span","badge warning",types[flag.kind] || "Review"),
      node("b","figure",paid(flag.amount_cents ?? flag.bill_total_cents)),node("span","recon-chevron","⌄")));
    const body = node("div","recon-body",node("p","",flag.detail));
    if (flag.card_line_id) body.append(node("p","body-sm","Card payment · "+flag.description+" · "+day(flag.line_date)+" · "+paid(flag.amount_cents)));
    if (flag.bill_id) body.append(node("p","body-sm","Saved bill · "+flag.shop+" · "+day(flag.bill_date)+" · "+paid(flag.bill_total_cents)),billLink(flag,"Open full bill"));
    const feedback = node("p","body-sm");
    feedback.setAttribute("role","status");
    if (flag.kind === "missing_receipt") {
      const button = node("button","btn outline sm","Upload receipt");
      button.onclick = () => uploadFor(flag);
      body.append(button);
    }
    for (const option of flag.options || []) {
      const button = node("button","btn accent sm","Match bill");
      button.onclick = async () => {
        const selected = person();
        button.disabled = true;
        try {
          await api("/reconcile/flags/"+encodeURIComponent(flag.id)+"/choose",{method:"POST",
            headers:{"Content-Type":"application/json"},body:JSON.stringify({bill_id:option.bill_id})});
          if (selected===person()) message.textContent="Bill matched.";
        } catch { if (selected===person()) feedback.textContent="Match unavailable. Refresh and check the current options."; button.disabled=false; return; }
        await load();
      };
      body.append(node("div","recon-option",node("span","",option.shop+" · "+day(option.bill_date)+" · "+money(option.total_cents)),
        billLink(option,"Open full bill"),button));
    }
    if (flag.kind !== "choose_match") {
      const resolve = node("button","btn accent sm","Reviewed and resolved");
      const hint = flag.kind === "amount_mismatch" ? "Confirm the displayed bill belongs to this payment. Both original amounts are retained."
        : flag.kind === "missing_receipt" ? "Close this exception without a receipt. The payment will remain unlinked."
        : "Confirm you checked this bill and close the flag.";
      resolve.onclick = async () => {
        const selected = person();
        resolve.disabled = true;
        try {
          await api("/reconcile/flags/"+encodeURIComponent(flag.id)+"/resolve",{method:"POST"});
          if (selected===person()) message.textContent="Flag closed.";
          if (row.isConnected) await load();
        } catch {
          feedback.textContent = "Could not resolve this flag. Refresh the queue and check the evidence.";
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
    if (!month.value) { queue.replaceChildren(node("p","secondary","Choose the statement month to see its payments.")); return; }
    queue.replaceChildren(node("p","secondary","Loading statement…"));
    try {
      const data = await api("/reconcile/workspace?"+new URLSearchParams({person_id:person(),month:month.value}));
      if (id !== version) return;
      stats.replaceChildren(metric("Statement lines",data.lines,""),metric("Matched bills",data.matched,"matched"),
        metric("Open flags",data.flags.length,"flagged"));
      count.textContent=String(data.flags.length);
      queue.replaceChildren(...data.flags.map(item));
      if (!data.flags.length) queue.append(node("p","secondary",data.lines?"No open flags for this month.":"Import a statement to start reviewing this month."));
      const rules=node("details","recon-resource",node("summary","","Fund rules"));
      for(const page of data.rules) for(const section of page.sections) {
        rules.append(node("details","rule",node("summary","",section.title+" · p. "+page.page),
          node("p","",section.text.split("\n").slice(1).join("\n"))));
      }
      const links=node("details","recon-resource",node("summary","","Linked payments"));
      links.append(node("p","secondary",data.graph==="available"?data.links.length+(data.links.length===1?" card payment linked to a bill":" card payments linked to bills"):
        "Linked payments are unavailable right now."));
      for(const link of data.links) links.append(billLink({...link,person_id:person()},link.shop+" · "+paid(link.amount_cents)+" · "+day(link.date)));
      evidence.replaceChildren(node("h2","title","Evidence"),rules,links);
    } catch { if(id===version) queue.replaceChildren(node("p","","Could not load this statement."),el("button",{className:"btn outline sm",onclick:load},"Try again")); }
  }
  form.onsubmit=async event=>{
    event.preventDefault();
    const selected=person(), data=new FormData();
    data.append("person_id",selected); data.append("month",month.value); data.append("file",file.files[0]);
    message.className="status"; submit.disabled=true; message.textContent="Matching statement…";
    try {
      const result=await api("/reconcile/statements",{method:"POST",body:data});
      if(selected===person()){message.textContent=result.matched+" of "+result.lines+" lines matched."; await load();}
    } catch(error){if(selected===person()) { message.className="status error"; message.textContent=importErrors[error.reason] || "We could not import this statement. Check the file and try again."; }}
    finally {submit.disabled=false;}
  };
  // Loaded when the tab is on screen (by a click, the arrow keys or another part sending the person here), so a
  // hidden tab never shows old figures and costs nothing while it is away.
  const shown = () => app.shown("reconcile");
  function reset(){file.value="";message.textContent="";if(shown()) load();}
  month.onchange=reset;
  document.addEventListener("personchange",reset);
  // The Assist chat imports statements too: it says the same words when one is refused, and this tab catches up.
  app.statementMessage = error => importErrors[error.reason] || "We could not import this statement. Check the file and try again.";
  document.addEventListener("statementimported",event=>{ if(event.detail.person_id===person()) { month.value=event.detail.month; if(shown()) load(); } });
  document.addEventListener("billsaved",()=>{ if(shown()) load(); });
  document.addEventListener("tabshown",event=>{ if(event.detail==="reconcile") load(); });
})();
