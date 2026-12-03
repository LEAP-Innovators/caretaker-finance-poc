(() => {
  const {el, api, person, money, billLink, uploadFor} = window.app;
  const node = (tag, cls, ...children) => el(tag, {className: cls}, ...children);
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
  const types = {choose_match:"Choose a bill",duplicate_bill:"Possible duplicate",missing_receipt:"Missing receipt",
    amount_mismatch:"Amount difference",unusual_amount:"Unusual amount"};
  let version = 0;
  function item(flag) {
    const title = flag.shop || flag.description || types[flag.kind];
    const row = node("details","recon-row");
    row.append(node("summary","recon-summary",
      node("span","recon-label",node("small","secondary",flag.line_date || flag.bill_date || ""),
        node("strong","",title)),node("span","badge warning",types[flag.kind] || "Review"),
      node("b","figure",money(flag.amount_cents)),node("span","recon-chevron","⌄")));
    const body = node("div","recon-body",node("p","",flag.detail));
    if (flag.bill_id) body.append(billLink(flag,"Open saved bill"));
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
        } catch { if (selected===person()) message.textContent="Match unavailable. Check the current options."; }
        await load();
      };
      body.append(node("div","recon-option",node("span","",option.shop+" · "+option.bill_date+" · "+money(option.total_cents)),
        billLink(option,"View"),button));
    }
    row.append(body);
    return row;
  }
  function metric(label,value,cls) {
    return node("div","recon-metric "+cls,node("span","",label),node("strong","figure",String(value)));
  }
  async function load() {
    const id = ++version;
    stats.replaceChildren(); evidence.replaceChildren(); count.textContent="";
    queue.replaceChildren(node("p","secondary","Loading statement…"));
    if (!person() || !month.value) return;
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
      links.append(node("p","secondary",data.graph==="available"?data.links.length+" graph matches":
        "Graph "+(data.graph==="off"?"offline":"unavailable")));
      for(const link of data.links) links.append(billLink({...link,person_id:person()},link.shop+" · "+money(link.amount_cents)+" · "+link.date));
      evidence.replaceChildren(node("h2","title","Evidence"),rules,links,node("small","secondary",data.workflow+" processing"));
    } catch { if(id===version) queue.replaceChildren(node("p","","Could not load this statement."),el("button",{className:"btn outline sm",onclick:load},"Try again")); }
  }
  form.onsubmit=async event=>{
    event.preventDefault();
    const selected=person(), data=new FormData();
    data.append("person_id",selected); data.append("month",month.value); data.append("file",file.files[0]);
    submit.disabled=true; message.textContent="Matching statement…";
    try {
      const result=await api("/reconcile/statements",{method:"POST",body:data});
      if(selected===person()){message.textContent=result.matched+" of "+result.lines+" lines matched."; await load();}
    } catch(error){if(selected===person()) message.textContent=String(error.reason || "Import failed").replaceAll("_"," ");}
    finally {submit.disabled=false;}
  };
  function reset(){file.value="";message.textContent="";load();}
  month.onchange=reset;
  document.addEventListener("personchange",reset);
  document.querySelector("#tab-reconcile").addEventListener("click",load);
})();
