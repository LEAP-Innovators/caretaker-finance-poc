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

Python 3.12 or newer.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app --port 8080
```

Open http://127.0.0.1:8080. The first start fills the database from `seed/`, so every run starts the same.
Delete the `data` folder to start again.

The demo bill is `seed/photos/demo_walmart_person_a.jpg`. It reads without Azure: the reader's answers for the seed
photos are saved in `seed/drafts`.

## Keys

Copy `.env.example` to `.env` and fill it in on your own machine. `.env` is ignored by git; never commit a key.

## Check your work

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m evals.run
.venv\Scripts\python -m evals.run --live
```

The plain eval run needs no Azure and no model. `--live` reads the labelled photos with Azure (keys in `.env`).
Add your eval cases to `CHECKS` in `evals/run.py`; every Must has to pass before you merge.

## The page

One HTML page in the Green design system, light and dark. Use the classes listed at the top of `app/web/app.css`
so all three tabs look like one product.
