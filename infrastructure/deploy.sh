#!/usr/bin/env bash
# One-command deployment: infra -> database schema -> config blobs -> function code.
#
#   export BRAVE_API_KEY=... FIRECRAWL_API_KEY=... GEMINI_API_KEY=... POSTGRES_ADMIN_PASSWORD=...
#   cp infrastructure/main.bicepparam.example infrastructure/main.bicepparam   # edit values
#   ./infrastructure/deploy.sh <resource-group> <location>
#
# Requires: az CLI (logged in), Azure Functions Core Tools (func), python3.
set -euo pipefail

RG="${1:?usage: deploy.sh <resource-group> <location>}"
LOC="${2:?usage: deploy.sh <resource-group> <location>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
: "${BRAVE_API_KEY:?}" "${FIRECRAWL_API_KEY:?}" "${GEMINI_API_KEY:?}" "${POSTGRES_ADMIN_PASSWORD:?}"

echo "==> resource group"
az group create -n "$RG" -l "$LOC" -o none

echo "==> infrastructure (Bicep)"
OUT=$(az deployment group create -g "$RG" -f "$HERE/main.bicep" -p "$HERE/main.bicepparam" \
      --query properties.outputs -o json)
FUNC=$(echo "$OUT" | python3 -c 'import sys,json; print(json.load(sys.stdin)["functionAppName"]["value"])')
STORAGE=$(echo "$OUT" | python3 -c 'import sys,json; print(json.load(sys.stdin)["storageAccountName"]["value"])')
PGHOST=$(echo "$OUT" | python3 -c 'import sys,json; print(json.load(sys.stdin)["postgresHost"]["value"])')
PGNAME=$(echo "$PGHOST" | cut -d. -f1)

echo "==> database migration (temporary firewall rule for this machine)"
MYIP=$(curl -s https://api.ipify.org)
az postgres flexible-server firewall-rule create -g "$RG" --server-name "$PGNAME" --rule-name tmp-deploy \
   --start-ip-address "$MYIP" --end-ip-address "$MYIP" -o none
DATABASE_CONNECTION_STRING="postgresql://jobsadmin:${POSTGRES_ADMIN_PASSWORD}@${PGHOST}:5432/jobs?sslmode=require" \
   python3 "$ROOT/scripts/migrate.py"
az postgres flexible-server firewall-rule delete -g "$RG" --server-name "$PGNAME" --rule-name tmp-deploy --yes -o none

echo "==> config blobs (only if absent - never overwrites your edits)"
for f in profile search_queries; do
  if [[ -f "$ROOT/config/$f.json" ]]; then
    az storage blob upload --auth-mode login --account-name "$STORAGE" -c config -n "$f.json" \
       -f "$ROOT/config/$f.json" --overwrite false -o none 2>/dev/null || echo "   $f.json already exists, left untouched"
  else
    echo "   NOTE: config/$f.json not found - create it from config/$f.example.json and upload it"
  fi
done

echo "==> function code"
( cd "$ROOT" && func azure functionapp publish "$FUNC" --python )

echo "Done. Function App: $FUNC"
