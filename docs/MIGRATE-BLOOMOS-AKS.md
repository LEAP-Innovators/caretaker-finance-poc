# Move the Caretaker Finance PoC to `bloomos-aks`

The hosted demo today is a **single VM** (`vm-ndc-primitives-poc`, `rg-accelerator-apps`) with Docker Compose
(`LEAP-Innovators/ndc-primitives-infra`): app + local PostgreSQL + local Temporal + LiteLLM + Langfuse behind Caddy on
`ndc-primitives-poc-0f9c.centralus.cloudapp.azure.com`. This document is the target on **Bloom's shared cluster**
(`bloomos-aks`, `bloom-corp-rg`), aligned with `LEAP-Innovators/bloomos-infra` and the Python services in
`thebloomos_services` (Helm chart `deploy/helm/bloom-service`).

## Target shape (QA first)

| Piece | Today (VM) | On `bloomos-aks` |
| --- | --- | --- |
| App | One container (API + Temporal worker), port 8080 | One Deployment in `bloomos-qa`, `replicas: 1`, same image |
| Browser URL | Caddy on the VM (`ndc-primitives-poc-…cloudapp.azure.com`) | **`https://primitives.nxleap.com/`** (Cloudflare Worker → APIM); origin is still the app on AKS |
| API origin | Same VM | **APIM** `https://api.thebloom.farm/qa/caretaker/` (app already supports a gateway path) |
| Postgres + AGE | `app-db` container | Database **`caretaker-poc`** on `bloom-production-pg-vmjae`; `AGE` on `azure.extensions` |
| Temporal | Dedicated container | **`temporal.platform-temporal.svc:7233`**, namespace **`caretaker-poc`**, queue prefix **`aks-qa-`** |
| Models | Azure OpenAI in `DEPLOY_ENV` | Same `UPSTREAM_*` secrets from Key Vault (no LiteLLM required) |
| Traces | Local Langfuse | Optional: in-cluster **`langfuse.platform-langfuse.svc:3000`** or staff `traces.thebloom.farm` |
| Receipt blobs | `stndcpoc0f9c8489/receipts` | **QA storage** `bloomqavmjaest/receipts` (or a dedicated container) via workload identity |
| Deploy | Self-hosted runner + compose | **GitHub Actions** → ACR `bloom/caretaker-poc` → Helm (same chart as Listen) |

Prod is out of scope until QA is stable; the PoC still uses **`X-Caller`** (no Entra in the app). Put APIM or a
demo login in front if the URL is not team-only.

## Infra checklist (`bloomos-infra`)

1. **`infra/services.bicep`**: `caretaker` QA service at internal IP **`10.40.3.99`**, identity `id-caretaker-qa`, APIM
   API path `qa/caretaker`.
2. **Postgres**: Bicep database `caretaker-poc`; one-off job (like agent-platform) creates login `caretaker` + `create
   extension age`; add **`AGE`** to `azure.extensions` on the flexible server (restart once).
3. **Key Vault**: all runtime secrets (Azure OpenAI `UPSTREAM_*`, Langfuse keys, `DATABASE_URL`, demo login) — see
   `bloomos-infra/scripts/caretaker-secrets.sh` and `caretaker-secrets-from-env.sh` (import from VM `DEPLOY_ENV` /
   `.env`). CSI → `caretaker-secrets` in `bloomos-qa`; Helm mapping in `deploy/values/bloomos-qa.yaml`.
4. **Temporal**: After platform Temporal is healthy, register namespace `caretaker-poc` (72h retention is fine for PoC).
5. **Deploy workflow** in this repo: build `Dockerfile` → push ACR → `helm upgrade` with
   `deploy/values/bloomos-qa.yaml` and the shared `bloom-service` chart from `thebloomos_services` (pin chart ref in
   workflow).

## Cloudflare (browser / “frontend”)

The UI is **not** a separate static bundle today: `app/web` is served by the same FastAPI process as the API
(`docs/HOSTING.md`). On Bloom you do **not** need Cloudflare Pages unless you later split the UI from the API.

Use **`https://primitives.nxleap.com/`** on the **`nxleap.com`** Cloudflare zone:

1. **Worker** — `deploy/cloudflare/` in this repo proxies each request to
   `https://api.thebloom.farm/qa/caretaker` + the same path. The browser sees one origin (`primitives.nxleap.com`);
   relative links and `fetch` stay correct. Always share the URL **with a trailing `/`**.
2. **Deploy** — `cd deploy/cloudflare && npx wrangler deploy` after AKS + APIM are live (`deploy/cloudflare/README.md`).
3. **Optional** — Cloudflare Access on `primitives.nxleap.com` (replacing Caddy on the VM). The app’s
   `DEMO_SESSION_SECRET` login remains available if you prefer an app-level gate instead.
4. **Do not** point `primitives.nxleap.com` at the VM after cutover.

TLS: Worker → APIM uses **Full (strict)** to `api.thebloom.farm`. Infra checklist: `bloomos-infra/docs/CARETAKER-POC-AKS.md`.

## VM retirement (done / in progress)

The VM path is **retired**:

- **`publish-release.yml`** — no push to `ndc-primitives-infra` (manual dispatch only).
- **`ndc-primitives-infra`** — push deploy disabled; see `RETIRED.md`.
- **Azure** — `bloomos-infra/scripts/decommission-ndc-primitives-vm.sh` deletes `vm-ndc-primitives-poc` and its
  VNet/NSG/Public IP. Storage `stndcpoc0f9c8489` is kept until QA blobs are verified.

Team URL: **`https://primitives.nxleap.com/`**. Before deleting the VM, confirm AKS + Worker are live:

```bash
curl -fsS https://api.thebloom.farm/qa/caretaker/health/ready
curl -fsS https://primitives.nxleap.com/health/ready
```

Before retirement: deploy to AKS; `python -m scripts.temporal_check` in the pod; smoke APIM and the Cloudflare URL.
Optional: one-time `pg_dump` / restore from VM Postgres into `caretaker-poc` (or re-seed).

## Related

- Runtime contract: `docs/HOSTING.md`
- Agent platform (Temporal/Langfuse on the same cluster): `bloomos-infra/docs/AGENT-PLATFORM.md`