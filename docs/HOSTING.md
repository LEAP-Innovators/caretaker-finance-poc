# Hosting the PoC

One container (`Dockerfile`): the page, the API and the Temporal worker in one process on port 8080, and one
PostgreSQL database beside it (its tables, and the graph with Apache AGE). The build runs the tests and offline evals
first, on a PostgreSQL it starts inside the build; a failing test stops the build.

## What the host must give it

| Need | Value |
| --- | --- |
| Port | 8080 |
| Health | liveness `GET /health/live`, readiness `GET /health/ready` (the database answers and Temporal answers) |
| User and disk | Runs as user 1654. The root disk can be read-only; it writes only under `/tmp` (an empty, writable volume): uploaded photos and new reads. Policy files go to Blob storage (below) |
| Database | PostgreSQL 16 or newer with the Apache AGE extension (below). The app makes its tables on first start |
| Replicas | **1** for now: one worker per deployment keeps the follow-up work in order |
| Data | Kept in the database across restarts. The seed (`seed/`) is loaded once, into an empty database |
| Path | Works at `/` or under a gateway path (for example `/qa/caretaker/`); links on the page are relative. Share the address with the final `/` |

## Settings (environment variables)

Plain settings:

| Setting | Value |
| --- | --- |
| `TEMPORAL_ADDRESS` | the Temporal frontend's host and port, as the pod reaches it (no `https://`) |
| `TEMPORAL_NAMESPACE` | the namespace the server's owner made for the app (`caretaker-poc`, also the app's default) |
| `TEMPORAL_TLS_CA` | path to the Temporal server's CA certificate mounted in the pod, if its TLS uses a private CA (TLS then turns on by itself) |
| `TEMPORAL_QUEUE_PREFIX` | `hosted-` (the image's default): queues `hosted-receipts`, `hosted-reconcile`, `hosted-summarizer`, `hosted-flows`, `hosted-safe` |
| `TEMPORAL_MAKE_ENDPOINTS` | leave empty: the app makes its Nexus endpoint `hosted-caretaker-receipts`. Set `0` if the server's owner makes it instead |
| `UPSTREAM_API_BASE` | the Azure OpenAI resource, `https://<resource>.openai.azure.com` |
| `UPSTREAM_MODEL` | `azure/<chat deployment>`: the model for answers and categories |
| `UPSTREAM_EMBED_MODEL` | `azure/<embedding deployment>`, for GraphRAG search (optional) |
| `UPSTREAM_API_VERSION` | optional; empty uses the version set in `app/llm.py` |
| `GRAPH_NAME` | `caretaker_graph` (the image's default): the graph's name in the database. Empty turns the graph off |
| `DB_SCHEMA` | optional; the schema the tables live in (default `public`) |
| `SAFE_CONTAINER_URL` | SAFE's policy files: a Blob container, `https://<account>.blob.core.windows.net/<container>`, reached with the pod's managed identity (`AZURE_CLIENT_ID`, role Storage Blob Data Contributor on the container). Empty keeps them on the pod's disk, lost on restart |
| `RECEIPT_CONTAINER_URL` | the reviewed receipt photos: a Blob container, reached the same way (`AZURE_CLIENT_ID`). Empty keeps them on the pod's disk (`PHOTO_DIR`), lost on restart: on a host without a lasting volume, set it. `/health` says which (`photos`) |
| `FORWARDED_ALLOW_IPS` | optional; the proxies whose `X-Forwarded-For` is believed. The image trusts private addresses only (an ingress in the cluster); set it when the ingress has a public address |
| `DEMO_USERNAME` | optional; the demo sign-in's username (default `demo`) |
| `LANGFUSE_HOST` | the Langfuse address, for traces (optional: without it, or without its keys, nothing is traced) |
| `LANGFUSE_ENVIRONMENT` | optional label on every trace, for example `live` |
| `LANGFUSE_CONTENT` | optional; `off` keeps questions, answers and model messages out of Langfuse |

Secrets, from the host's secret store, never in a file or the image:

| Secret | What |
| --- | --- |
| `UPSTREAM_API_KEY` | the Azure OpenAI key |
| `DATABASE_URL` | `postgresql://<user>:<password>@<server>.postgres.database.azure.com:5432/<database>?sslmode=require` |
| `SAFE_STORAGE_CONNECTION_STRING` | only if the pod has no managed identity: the storage account's connection string, instead of the identity |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | the Langfuse project's keys (only with `LANGFUSE_HOST`) |
| `DEMO_SESSION_SECRET` | optional; turns on the shared demo sign-in (a long random value that signs the session cookie). Empty: no sign-in, so put the app behind a gateway that signs people in |
| `DEMO_PASSWORD_HASH` | needed with `DEMO_SESSION_SECRET`: the bcrypt hash of the demo password (not the password). Without it, or with a value that is no bcrypt hash, the sign-in page answers "Sign-in is not set up yet" |

The app calls Azure OpenAI itself (no `LITELLM_URL`): no model gateway is needed beside it. `GET /health` shows
`"model": "azure"` when these are set.

Receipt photos are read inside the app, on the pod's CPU (PP-OCRv6 small through RapidOCR and ONNX Runtime): no reader
service, key or GPU. The models (31 MB) come inside the image (the `rapidocr` package), so nothing is downloaded at run
time. Measured on a laptop CPU: a photo reads in 0.4 to 1 second (the first one after a start also loads the models:
2 to 3 seconds), and the app grows from about 105 MB to about 215 MB once it has read, with peaks near 350 MB while
reading. Give the pod 512 MB of memory or more.

Traces: with the three Langfuse settings the app sends its own traces (`app/tracing.py`), whichever way model calls go.
Each question in the chat is one trace (the conversation is its session, the caller its user) with a span per look-up
and a generation per model call (model and tokens); each receipt scan step and card statement step is a trace too,
grouped by the scan or the statement. Look-ups and scan steps record counts, never amounts or receipt text. If
Langfuse is down the app carries on and sends nothing. `GET /health` shows `"tracing": "langfuse"` when it is on.
Through a LiteLLM gateway that also logs to Langfuse, the gateway's entry joins the same trace.

## The database

Azure Database for PostgreSQL flexible server, PostgreSQL 16 or 17. Apache AGE (the graph) must be allowed once by
the server's owner, then the app makes the rest:

1. Server parameters: add `AGE` to `azure.extensions` and `age` to `shared_preload_libraries`, then restart the server.
2. The app's user needs to make tables in its database (the owner of the database is enough). On its first sync the app
   runs `create extension if not exists age` and makes the graph; if the user may not make the extension, the
   server's owner runs `create extension age;` in the app's database once.

Without AGE the app still works: saving, matching and the chat read the tables, and the graph step reports "behind".
`GET /health` shows `"graph": "age"` when `GRAPH_NAME` is set.

Moving the data of an app that ran on the earlier SQLite file: `python -m scripts.copy_sqlite_to_postgres <poc.db>`
with `DATABASE_URL` set copies every row once, into empty tables (it refuses tables that already hold rows).

## Put the demo back to its starting state

The **Reset demo data (QA)** workflow (run by hand, with the word RESET typed) runs `scripts/demo_reset.py` in the pod:
it moves the app's own tables aside into a schema of their own (`kept_<time>`) and loads the seed again, restarts the
app, imports the seed's statements, records the Walmart receipt of Nov 14 and picks the Great Clips receipt of Nov 12,
then checks the numbers the demo script starts from (Agnes Ellis, November 2026: 9 of 13 reconciled, 4 exceptions,
12 receipts). Nothing is deleted: what people did in the demo stays in the kept schema, whose name the run prints, and
running the workflow again with that name in `put_back` brings it back into use (what it replaces is kept the same
way). It refuses a database whose residents are not the seed's made-up ones. Receipt photos and policy files already
in storage are left alone. A kept schema that is no longer wanted is dropped by hand.

## Check it after a deploy

```
python -m scripts.temporal_check        # inside the pod: settings, connection, a test workflow, the 5 workers
```

Then open the page, scan `seed/photos/demo_walmart_person_a.jpg`, save it, and ask "How much did Agnes Ellis spend on
groceries in November 2026?". The runs show on the Temporal screen in the app's namespace, with ids
starting `hosted-`. `GET /health` shows `"policies"`: the published policies (42 CFR 483.10 and the SSA payee guide)
are read once at the first start; ask "Can we charge a resident for a haircut?" and the answer cites 42 CFR 483.10
(f)(11)(i). Other MCP clients reach SAFE at `/safe/mcp` (tools `ask_policy`, `search_policies`, `list_policies`,
`add_policy`).

## Before people outside the team use it

The PoC has no sign-in: the page says who is asking in the `X-Caller` header. Keep the address to the team, or put the
host's sign-in in front of it, until real sign-in is added.

## Tried locally

The image was run with a read-only disk, only `/tmp` writable, user 1654, no Linux capabilities, behind a stand-in
gateway serving it under `/qa/caretaker/`, against a Temporal namespace `client_primitive_workflows`: the check passed,
and a scan, save, chat answer and statement import all ran through Temporal, with the model called straight on Azure.
