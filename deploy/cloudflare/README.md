# `primitives.nxleap.com` (Cloudflare Worker)

Team URL for the Caretaker Finance PoC on **`bloomos-aks`**. The Worker proxies to APIM:

`https://api.thebloom.farm/qa/caretaker/…`

The app (HTML, API, MCP) still runs in the cluster; this is only the public edge. Share links with a **trailing slash**
(`https://primitives.nxleap.com/`).

## Prerequisites

- Caretaker deployed on AKS and healthy at `https://api.thebloom.farm/qa/caretaker/health/ready`
- DNS: proxied **`primitives`** on `nxleap.com` (A + AAAA). Repair: `scripts/cloudflare-primitives-edge.sh` after `cf auth login`
- Worker script name: **`primitives-nxleap-proxy`** (route `primitives.nxleap.com/*` on the zone)
- Optional: Cloudflare Access on `primitives.nxleap.com` to replace the VM Caddy demo login

## Deploy

**Team (preferred):** GitHub Actions → **Deploy Caretaker QA (team)** or **Deploy Cloudflare (primitives.nxleap.com)**.
See `docs/DEPLOY-TEAM.md`.

**Local** (emergency only):

```bash
cd deploy/cloudflare
npx wrangler@4 deploy
```

Use `CLOUDFLARE_API_TOKEN` (Workers + Zone DNS) or `wrangler login`.

## Verify

```bash
curl -fsS https://primitives.nxleap.com/health/ready
```

Open `https://primitives.nxleap.com/` in a browser after cutover.

## Origin changes

Edit `API_PREFIX` in `src/worker.js` if the APIM path changes (for example a prod prefix later).