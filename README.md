# Caretaker Finance PoC

A finance bot over the bills caretakers upload for the people they look after. Three parts in one app:

| Part | Owner | Code | Page |
| --- | --- | --- | --- |
| Receipt Scanning | Pushkar | `app/receipts/` | `app/web/receipts.js` |
| Reconciliation | Tanuj | `app/reconcile/` | `app/web/reconcile.js` |
| Summarizer | Pranathi | `app/summarizer/` | `app/web/chat.js` |

The spec (what each part builds, the shared contract, rubrics and evals) is the Caretaker Finance Bot PoC Spec.

Reconciliation and Summarizer start with their rules already in place and tested (`tests/reconcile`,
`tests/summarizer`): the statement reader, matcher and unusual-amount check, and the question loop with its answer
guards. What is left for each is listed at the top of its `routes.py`.

## Run it

Python 3.12 or newer, and Docker Desktop.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m scripts.local_env
docker compose up -d
.venv\Scripts\python -m uvicorn app.main:app --port 8080
```

`scripts.local_env` writes this machine's platform passwords and settings into `.env` (only what is missing).
Open http://127.0.0.1:8080. The first start fills the database from `seed/`, so every run starts the same.
Delete the `data` folder to start again.

The demo bill is `seed/photos/demo_walmart_person_a.jpg`. It reads without Azure: the reader's answers for the seed
photos are saved in `seed/drafts`.

## The platform

| What | Where | What it does |
| --- | --- | --- |
| Temporal | http://localhost:8233 (namespace caretaker-poc) | Every part's work runs as a workflow; the worker starts with the app |
| LiteLLM | http://localhost:4000 | The one gateway for model calls; the app asks for `poc-model` |
| Langfuse | http://localhost:3100 (admin@caretaker.local, password in `.env`) | A trace of every model call, named by part and step |

Set the real model in `.env`: `UPSTREAM_MODEL` (LiteLLM naming, for example `azure/<deployment>`),
`UPSTREAM_API_KEY` and, for Azure, `UPSTREAM_API_BASE`, then `docker compose up -d litellm`. Until then model calls
fail in about two seconds and the work goes to a person. Moving to the shared Temporal, LiteLLM and Langfuse is a change
to `.env` only.

How a part runs on Temporal: `app/receipts/workflows.py` (the workflow, nothing imported from the app),
`app/receipts/steps.py` (the steps), `app/worker.py` (add your steps module to `PARTS`), and `temporal.run(...)` in the
route. The notes at the top of `app/temporal.py` and of each `routes.py` say the rest.

## Permissions

Each part declares its own permissions in `app/<part>/capability.json`. Roles are in
`app/access.json`: a caretaker scans, saves, reconciles and asks for their own people only; a fund officer reads and
asks for everyone and changes nothing; an admin does everything. There is no sign-in in the PoC: the caller comes in
the `X-Caller` header, and the page sends the picked person's caretaker. In a route:
`caller = Depends(access.require("reconcile:write"))`, then `caller.check_person(person_id)`.

## Keys

`.env` holds every key and password and is ignored by git; never commit a key. `.env.example` lists the names.

## Check your work

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m evals.run
.venv\Scripts\python -m evals.run --live
```

The plain eval run needs no Azure and no model. `--live` reads the labelled photos with Azure (keys in `.env`).
`tests/test_platform_live.py` runs a scan through Temporal and a call through LiteLLM into Langfuse when
`docker compose` is up; it is skipped otherwise.
Add your eval cases to `CHECKS` in `evals/run.py`; every Must has to pass before you merge.

## The page

One HTML page in the Green design system, light and dark. Use the classes listed at the top of `app/web/app.css`
so all three tabs look like one product.
