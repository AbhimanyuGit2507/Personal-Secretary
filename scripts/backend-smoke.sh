#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
WEBHOOK_SECRET="${EVOLUTION_WEBHOOK_SECRET:-local-webhook-secret}"
SMOKE_RUN_ID="${SMOKE_RUN_ID:-$(date +%s)}"
EMAIL="${SMOKE_EMAIL:-smoke-${SMOKE_RUN_ID}@example.test}"
PASSWORD="${SMOKE_PASSWORD:-SmokePassw0rd!}"
PHONE_E164="${SMOKE_PHONE_E164:-+1555${SMOKE_RUN_ID: -7}}"
PHONE_JID="${PHONE_E164#+}@s.whatsapp.net"
RUN_WORKER_ASSERTIONS="${RUN_LOCAL_WORKER_ONCE:-1}"

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 2
  }
}

json_get() {
  python3 -c "import json,sys; data=json.load(sys.stdin); print(data${1})"
}

json_assert_non_empty() {
  python3 -c "import json,sys; assert len(json.load(sys.stdin)) >= 1"
}

post_json() {
  local path="$1"
  local body="$2"
  shift 2
  curl -fsS -H 'Content-Type: application/json' "$@" -d "$body" "${BASE_URL}${path}"
}

drain_workers() {
  if [[ "$RUN_WORKER_ASSERTIONS" == "1" ]]; then
    need make
    echo "== local worker drain =="
    make dispatch-once
    make worker-once
    make dispatch-once
    make worker-once
  fi
}

need curl
need python3

echo "== health/readiness =="
curl -fsS "${BASE_URL}/healthz" >/dev/null
curl -fsS "${BASE_URL}/readyz" >/dev/null

echo "== register/login =="
REGISTER_BODY=$(cat <<JSON
{"email":"${EMAIL}","password":"${PASSWORD}","timezone":"UTC","display_name":"Smoke User","phone_e164":"${PHONE_E164}"}
JSON
)
AUTH_JSON=$(post_json /api/v1/auth/register "$REGISTER_BODY")
ACCESS_TOKEN=$(printf '%s' "$AUTH_JSON" | json_get "['access_token']")
LOGIN_JSON=$(post_json /api/v1/auth/login "{\"email\":\"${EMAIL}\",\"password\":\"${PASSWORD}\"}")
ACCESS_TOKEN=$(printf '%s' "$LOGIN_JSON" | json_get "['access_token']")

API_KEY_JSON=$(post_json /api/v1/auth/api-keys '{"source_type":"chrome_extension","external_id":"smoke-extension","display_name":"Smoke Extension"}' -H "Authorization: Bearer ${ACCESS_TOKEN}")
API_KEY=$(printf '%s' "$API_KEY_JSON" | json_get "['api_key']")

echo "== explicit goal API =="
post_json /api/v1/goals '{"title":"Smoke DSA goal","description":"practice arrays","topic":"dsa","goal_type":"learning","target_date":"2025-01-05","priority":"medium"}' -H "Authorization: Bearer ${ACCESS_TOKEN}" >/dev/null
curl -fsS -H "Authorization: Bearer ${ACCESS_TOKEN}" "${BASE_URL}/api/v1/goals?limit=10" | json_assert_non_empty

echo "== browser ingestion with sanitized URL =="
EVENT_ID="smoke-browser-${SMOKE_RUN_ID}"
post_json /api/v1/events/browser "{\"events\":[{\"external_event_id\":\"${EVENT_ID}\",\"event_type\":\"active_tab\",\"occurred_at\":\"2025-01-01T00:00:00Z\",\"ended_at\":\"2025-01-01T00:05:00Z\",\"duration_seconds\":300,\"title\":\"LeetCode Smoke\",\"url\":\"https://leetcode.com/problems/two-sum?token=%5BREDACTED%5D&keep=yes\",\"privacy_level\":\"metadata_only\"}]}" -H "X-API-Key: ${API_KEY}" >/dev/null

echo "== manual event =="
post_json /api/v1/events/manual '{"text":"started studying ml","occurred_at":"2025-01-01T01:00:00Z","external_event_id":"smoke-manual-1"}' -H "Authorization: Bearer ${ACCESS_TOKEN}" >/dev/null

echo "== evolution webhook =="
WEBHOOK_BODY="{\"event\":\"messages.upsert\",\"instance\":\"personal\",\"data\":{\"key\":{\"id\":\"smoke-wamid-${SMOKE_RUN_ID}\",\"remoteJid\":\"${PHONE_JID}\",\"fromMe\":false},\"message\":{\"conversation\":\"what should i study today?\"},\"messageTimestamp\":1700000000}}"
post_json /api/v1/webhooks/evolution "$WEBHOOK_BODY" -H "x-webhook-token: ${WEBHOOK_SECRET}" >/dev/null

echo "== google import =="
IMPORT_FILE=$(mktemp)
cat >"$IMPORT_FILE" <<'JSON'
[
  {"time":"2025-01-01T02:00:00Z","title":"Visited GitHub","titleUrl":"https://github.com/AbhimanyuGit2507/Personal-Secretary","header":"Chrome","products":["Chrome"]}
]
JSON
curl -fsS -H "Authorization: Bearer ${ACCESS_TOKEN}" -F "file=@${IMPORT_FILE};filename=my-activity.json" "${BASE_URL}/api/v1/imports/google-history" >/dev/null
rm -f "$IMPORT_FILE"

drain_workers

echo "== event/session list endpoints =="
EVENTS_JSON=$(curl -fsS -H "Authorization: Bearer ${ACCESS_TOKEN}" "${BASE_URL}/api/v1/events?limit=10")
SESSIONS_JSON=$(curl -fsS -H "Authorization: Bearer ${ACCESS_TOKEN}" "${BASE_URL}/api/v1/sessions?limit=10")
if [[ "$RUN_WORKER_ASSERTIONS" == "1" ]]; then
  printf '%s' "$EVENTS_JSON" | json_assert_non_empty
  printf '%s' "$SESSIONS_JSON" | json_assert_non_empty
else
  echo "RUN_LOCAL_WORKER_ONCE=0: API-only smoke completed without worker normalization assertions."
fi

echo "Smoke flow completed for ${BASE_URL} (user ${EMAIL})."
