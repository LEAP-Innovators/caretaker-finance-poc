# Team deploy (Caretaker QA)

No laptop deploys. Use **GitHub Actions** on this repository with the **`qa`** environment (org admins configure Azure
and Cloudflare secrets once).

## One-click (recommended)

1. Open **Actions** → **Deploy Caretaker QA (team)** → **Run workflow**.
2. Choose **target**:
   - **both** — new image on `bloomos-aks`, then update `https://primitives.nxleap.com/` Worker (default after merges).
   - **backend** — AKS + APIM only (`https://api.thebloom.farm/qa/caretaker/`).
   - **cloudflare** — edge only (`https://primitives.nxleap.com/`); use after Worker or APIM path changes.
3. **ref** — branch or tag for the backend build (default `main`).

## Automatic deploys on `main`

| Workflow | When | What |
| --- | --- | --- |
| **Deploy AKS (QA)** | Every push to `main` | Backend container on the cluster |
| **Deploy Cloudflare** | Push that touches `deploy/cloudflare/` | Worker route on `primitives.nxleap.com` |

## Verify

```bash
curl -fsS https://api.thebloom.farm/qa/caretaker/health/ready
curl -fsS https://primitives.nxleap.com/health/ready
```

Open **`https://primitives.nxleap.com/`** (trailing slash) in the browser.

## Owner setup (once)

GitHub **Environment `qa`** on **caretaker-finance-poc**:

| Kind | Name | Notes |
| --- | --- | --- |
| Variable | `AZURE_CLIENT_ID` | `id-bloomos-services-gha-qa` |
| Variable | `AZURE_TENANT_ID` | Bloom Entra tenant |
| Variable | `AZURE_SUBSCRIPTION_ID` | Bloom subscription |
| Variable | `CARETAKER_IDENTITY_CLIENT_ID` | `id-caretaker-qa` |
| Secret | `CLOUDFLARE_API_TOKEN` | Same as **bloom-farm** `production` (sync once below) |
| Secret | `CLOUDFLARE_ACCOUNT_ID` | Same as bloom-farm `production` |

**One-time sync (org practice):** In **bloom-farm**, run **Actions → Sync Cloudflare secrets to caretaker qa**. That copies the credentials from bloom-farm’s `production` environment into caretaker’s `qa` environment. Re-run after rotating the Cloudflare API token.

**Alternate:** **bloom-farm → Caretaker primitives (Cloudflare edge)** deploys the Worker without copying secrets (uses bloom-farm `production` only).

Restrict **who can deploy** with environment protection rules (required reviewers) if you want approval before QA
changes.

Runtime config (OpenAI, Langfuse, database) lives in **Azure Key Vault**, not GitHub — see `bloomos-infra/docs/CARETAKER-POC-AKS.md`.

## Related

- Edge Worker: `deploy/cloudflare/README.md`
- Migration / architecture: `docs/MIGRATE-BLOOMOS-AKS.md`