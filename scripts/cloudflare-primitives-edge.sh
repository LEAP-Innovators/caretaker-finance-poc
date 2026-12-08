#!/usr/bin/env bash
# One-time / repair: DNS + Worker route for https://primitives.nxleap.com/
# Auth: cf auth login (dns_records:edit, workers_routes:write on nxleap.com)
set -euo pipefail

ZONE=${ZONE:-nxleap.com}
WORKER=${WORKER:-primitives-nxleap-proxy}
HOST=primitives.nxleap.com
CF=${CF:-cf}

if ! command -v "$CF" >/dev/null 2>&1; then
  echo "Install Cloudflare CLI: https://developers.cloudflare.com/workers/platform/cli/" >&2
  exit 1
fi
if ! "$CF" auth whoami >/dev/null 2>&1; then
  echo "Run: $CF auth login" >&2
  exit 1
fi

ensure_dns() {
  local type=$1 content=$2
  if "$CF" dns records list -z "$ZONE" --name-exact "$HOST" --type "$type" 2>/dev/null | grep -q "$content"; then
    echo "DNS $type already set"
    return 0
  fi
  if [ "$("$CF" dns records list -z "$ZONE" --name-exact "$HOST" --type "$type" 2>/dev/null | wc -c)" -gt 5 ]; then
    echo "DNS $type exists with different content; fix in dashboard: $HOST" >&2
    return 0
  fi
  "$CF" dns records create -z "$ZONE" --body "{\"type\":\"$type\",\"name\":\"primitives\",\"content\":\"$content\",\"proxied\":true}" >/dev/null
  echo "Created DNS $type for $HOST"
}

ensure_dns AAAA "100::"
ensure_dns A "104.21.7.125"

ZONE_ID=$("$CF" dns records list -z "$ZONE" --name-exact "$ZONE" --type NS 2>/dev/null | head -1 || true)
if [ -z "$ZONE_ID" ]; then
  ZONE_ID=$(python3 -c "import json,subprocess; z=json.loads(subprocess.check_output(['$CF','api','GET','/zones?name=$ZONE'],text=True)); print(z['result'][0]['id'])")
fi

TOKEN=$("$CF" auth token 2>/dev/null || true)
if [ -z "$TOKEN" ]; then
  echo "Could not get API token; set route manually to worker $WORKER on $HOST/*" >&2
  exit 1
fi

ROUTE_ID=$(curl -fsS "https://api.cloudflare.com/client/v4/zones/${ZONE_ID}/workers/routes" \
  -H "Authorization: Bearer ${TOKEN}" | python3 -c "import json,sys; d=json.load(sys.stdin); print(next((r['id'] for r in d.get('result',[]) if r.get('pattern')=='${HOST}/*'),''))")

if [ -n "$ROUTE_ID" ]; then
  curl -fsS -X PUT "https://api.cloudflare.com/client/v4/zones/${ZONE_ID}/workers/routes/${ROUTE_ID}" \
    -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
    --data "{\"pattern\":\"${HOST}/*\",\"script\":\"${WORKER}\"}" >/dev/null
  echo "Updated route ${HOST}/* -> ${WORKER}"
else
  curl -fsS -X POST "https://api.cloudflare.com/client/v4/zones/${ZONE_ID}/workers/routes" \
    -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
    --data "{\"pattern\":\"${HOST}/*\",\"script\":\"${WORKER}\"}" >/dev/null
  echo "Created route ${HOST}/* -> ${WORKER}"
fi

echo "Check: curl -fsS https://${HOST}/health/ready"