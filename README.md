# NDC Assist (Caretaker Finance PoC)

A finance bot over the bills caretakers upload for the people they look after. On the page it is NDC Assist, the first
screen on a phone or a computer: the Business Office Helper's chat, where each scan, statement or question comes back as
an A2UI card to approve (`app/web/cards.js`, drawn by `app/web/a2ui.js` like every answer). Receipts and Reconciliation
are full pages opened from links in the chat; there the orb brings NDC Assist back. Each resident has their own chat, and
a scan opens a chat of its own. Typed words change a bill card before it is saved ("change the total to $52.73",
`app/web/changes.js`), and a saved card says who saved it and when.
Three parts in one app:

| Part | Owner | Code | Page |
| --- | --- | --- | --- |
| Receipt Scanning | Pushkar | `app/receipts/` | `app/web/receipts.js` |
| Reconciliation | Tanuj | `app/reconcile/` | `app/web/reconcile.js` |
| Summarizer | Pranathi | `app/summarizer/` | `app/web/chat.js` |

The spec (what each part builds, the shared contract, rubrics and evals) is the Caretaker Finance Bot PoC Spec.

Reconciliation starts with its rules in place and tested (`tests/reconcile`): the statement reader, matcher and
unusual-amount check. The Summarizer's chat works end to end: the spending look-ups, `POST /chat` as a Temporal
workflow, the NDC Assist chat (the first screen) with the bills behind each answer, the policy look-up (SAFE, below),
the graph look-ups, and evals E9 to E12 and E14.

SAFE (`app/safe/`, the Policies page) keeps the company's policies. It is an internal admin tool: who manages SAFE
uploads or removes a policy (PDF, Markdown or text); it is kept in Azure Blob storage, read into sections and rules in
PostgreSQL and a knowledge graph (`<GRAPH_NAME>_safe`), and asked with answers that cite the section. Policies are the
company's and apply to everyone; no user owns one. The policies at the start are the published rules, not made up:
42 CFR 483.10(f)(10)-(11) (resident funds) and the SSA Guide for Organizational Representative Payees
(`seed/policies/`). The chat asks SAFE; other clients reach it at `/safe/mcp`. Eval E15.

The Anomaly Detector (`app/anomalies.py`) sorts each month into saved bill, anomaly and no bill saved, and names a
category that cost far more than in a usual month (a spending spike, judged on the three months before). Each item can
be opened and cleared by hand in the chat. The + menu also makes a family statement (print or save as PDF) and six
months of spending (`app/reports.py`). Scans, statements, lists and reports are kept as chats in the side list
(`POST /chats/note`); a list or report reopens as it stands now, and an older answer says the date of its figures.

Every chat answer is also an [A2UI](https://a2ui.org/specification/v1.0-a2ui/) v1.0 surface (`app/summarizer/a2ui.py`):
the answer, the steps and the bills as basic-catalog components plus their data, never HTML. Beside an answer that
found something sits a picture of it (`app/summarizer/visual.py`, built by code from the look-ups, never the model):
figure tiles, bars by shop or category, the statement lines backed by a bill, what is waiting for a look, and links
that open All bills or Card statements at that month. Each item waiting for a look can be handled right there: match
the right bill, mark it checked, scan the missing bill, or Review on the page (the same calls as Card statements). Bills
and statements are added in the chat only; the full pages show the data. A scan's card shows that scan only. The page
draws it with
`app/web/a2ui.js`, and an MCP client gets the same surface from the `ask` tool. The seed uses made-up names only.

## Run it

Python 3.12 or newer, and Docker Desktop.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m scripts.local_env
docker compose up -d
.venv\Scripts\python -m uvicorn app.main:app --port 8080
```

`scripts.local_env` writes this machine's platform passwords and settings into `.env` (only what is missing),
including `DATABASE_URL` for the app's PostgreSQL (`app-db` in docker compose, with Apache AGE for the graph).
Open http://127.0.0.1:8080. The first start makes the tables and fills them from `seed/`, so every run starts the same.
To start again, empty the database: `docker compose down app-db`, `docker volume rm caretaker-poc_app_db_data`, then
`docker compose up -d app-db`.

Bill photos are read on this machine (`app/receipts/reading.py`): PaddleOCR's PP-OCRv6 small models, run by RapidOCR
on ONNX Runtime, on the CPU (no GPU, no key, no charge per photo; the models come inside the `rapidocr` package). With a
model set, the model picks the shop, date, total, tax and items from the printed lines, and a value is kept only when it
is on the line it names; without one, or for what the model left out, the words pick them. A shop the person already
has saved bills from keeps the name those bills use ("WALMART #5521" is their "Walmart"). The demo bill is
`seed/photos/demo_walmart_person_a.jpg`; the reader's answers for the seed photos are saved in `seed/drafts`. A new
photo's answer is kept in `data/drafts` (git-ignored), so a real bill's text never goes into the repo.

## The platform

| What | Where | What it does |
| --- | --- | --- |
| Temporal | http://localhost:8233 (namespace caretaker-poc) | Every part's work runs as a workflow; the worker starts with the app |
| LiteLLM | http://localhost:4000 | The one gateway for model calls; the app asks for `poc-model` |
| Langfuse | http://localhost:3100 (admin@caretaker.local, password in `.env`) | A trace of every model call, named by part and step |
| PostgreSQL | localhost:5433 (user caretaker, password in `.env`) | The app's tables, and with Apache AGE the graph of people, bills, shops, categories, card lines and flags |
| MCP | http://127.0.0.1:8080/mcp/ (caller in the `X-Caller` header) | The parts as tools for agents: scan_bill, list_bills, list_flags, ask |

Set the real models in `.env`: `UPSTREAM_MODEL` for answers and `UPSTREAM_EMBED_MODEL` for GraphRAG vectors (LiteLLM
naming, for example `azure/<deployment>`), `UPSTREAM_API_KEY` and, for Azure, `UPSTREAM_API_BASE` (and
`UPSTREAM_API_VERSION` if needed), then `docker compose up -d litellm`. Until then model calls fail in about two seconds
and the work goes to a person. Moving to a shared Temporal, LiteLLM and Langfuse is a change to `.env` only. With no
`LITELLM_URL` set, the app calls Azure OpenAI itself with the same `UPSTREAM_*` settings (untraced): that is how
the hosted app runs.

To host the app (one container, built with the tests run first), see `docs/HOSTING.md`.

### A shared Temporal server

To use a Temporal server that is not this machine's own, change only the Temporal lines in `.env`
(`.env.example` lists them; the top of `app/temporal.py` says what each does), restart the app, then check:

```powershell
.venv\Scripts\python -m scripts.temporal_check
```

It checks the settings, connects, finds the namespace, sends a test workflow there and back (and times it), shows
whether the app's worker is connected, and whether the Nexus endpoint is there. It never prints a key.

Each laptop has its own database, so on a shared namespace each laptop's work must run on its own worker. The app
keeps them apart by itself: its task queues, workflow ids and Nexus endpoint all start with `TEMPORAL_QUEUE_PREFIX`
(set a readable one, such as `pushkar-`; unset, a made-up `dev-` name is used). If the server's owner makes the Nexus
endpoints, set `TEMPORAL_MAKE_ENDPOINTS=0` and give them the name and task queue the check prints. To go back to the
local server, set `TEMPORAL_ADDRESS=localhost:7233` again.

How a part runs on Temporal: `app/receipts/workflows.py` (the workflow, nothing imported from the app),
`app/receipts/steps.py` (the steps), `app/worker.py` (add your steps module to `PARTS`), and `temporal.run(...)` in the
route. The notes at the top of `app/temporal.py` and of each `routes.py` say the rest.

## How the parts join up

| When | What happens | Where |
| --- | --- | --- |
| A bill is saved | The BillSaved workflow matches card lines still waiting for a bill again, then writes the person's part of the graph. The save answer says what matched. | `app/flows`, `app/reconcile/rematch.py` |
| The app starts | The SyncGraph workflow writes the whole graph (the database stays the record) | `app/graph.py` |
| A flag says a bill is missing | `app.uploadFor(line)` opens Receipts, ready for that bill | `app/web/shell.js` |
| An answer or flag names a bill | `app.billLink(bill, text)` opens Receipts with that bill picked out | `app/web/shell.js` |
| An agent reads a bill | The MCP scan_bill tool goes through the receipts Nexus endpoint `caretaker-receipts` (operation read_receipt), which runs the same ScanBill workflow | `app/mcp_server.py`, `app/receipts/steps.py` |

A graph that is off or down never stops a save: the next sync catches up. Graph queries for the Summarizer go through
`graph.query(...)`, which always keeps to the caller's people.

## Permissions

Each part declares its own permissions in `app/<part>/capability.json`. Roles are in
`app/access.json`: a caretaker scans, saves, reconciles and asks for their own people only; a fund officer reads and
asks for everyone and changes nothing; an admin does everything. There is no sign-in in the PoC: the caller comes in
the `X-Caller` header, and the page sends the picked person's caretaker. In a route:
`caller = Depends(access.require("reconcile:write"))`, then `caller.check_person(person_id)`. The MCP tools use the
same checks, so an agent never sees or does more than the person it acts for.

## Keys

`.env` holds every key and password and is ignored by git; never commit a key. `.env.example` lists the names.

## Check your work

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m evals.run
.venv\Scripts\python -m evals.run --live
```

The tests and evals need the app's PostgreSQL (`docker compose up -d app-db`): each test works in a schema and
graph of its own, dropped after it, so the real tables are never touched (`TEST_DATABASE_URL` points them at another
database). The plain eval run needs no key and no model: E1 reads the 30 labelled photos on this machine and the words pick their fields; E9 to E12 and E14 (the chat's guardrails: off-topic questions get one fixed line, and with a resident picked only their data is read) use a scripted model that makes each golden question's look-up; E15 asks SAFE the golden policy questions (`evals/safe_golden.json`) and checks each answer cites the right section. `--live` also has the real model pick the labelled photos' fields and asks it the golden questions (keys in `.env`).
`tests/test_platform_live.py` runs a scan through Temporal, a call through LiteLLM into Langfuse, a saved bill through
matching into the graph, and an agent's scan across the Nexus endpoint when `docker compose` is up; it is skipped
otherwise.
Add your eval cases to `CHECKS` in `evals/run.py`; every Must has to pass before you merge.

## The page

One HTML page in the NDC Assist look (navy and indigo), light and dark. Use the classes listed at the top of `app/web/app.css`
so all three tabs look like one product.
