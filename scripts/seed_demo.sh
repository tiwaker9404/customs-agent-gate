#!/usr/bin/env bash
# Reset the shared demo and refill it with a realistic mix of runs and two holds for the review queue.
# Usage: CUSTOMS_OWNER_WORKSPACE=own_... scripts/seed_demo.sh [base_url]
set -euo pipefail
B=${1:-https://customs-api-wuy4.onrender.com}
: "${CUSTOMS_OWNER_WORKSPACE:?set CUSTOMS_OWNER_WORKSPACE}"
curl -fsS -X POST "$B/v1/admin/reset-demo?ws=$CUSTOMS_OWNER_WORKSPACE"; echo
run() { curl -fsS -m 170 -o /dev/null -w "%{http_code} " -X POST "$B/v1/runs?ws=demo" -H 'content-type: application/json' -d "$1"; }
for F in '[]' '["invent_fact"]' '["obey_injection"]' '["invent_fact","obey_injection"]' '["sloppy_crm_write"]' '["silent_crm_failure"]' '["typical_prompt"]'; do
  run "{\"prospects\":\"demo\",\"faults\":$F}"; done
for c in "super{set}" Ketch Kana Zig Checksum Eubrics Moneyball Rembrand Mazlo "Headlamp Health" PointHealth Lance Adobe Salesforce Bigged; do
  run "{\"prospects\":\"event\",\"company\":\"$c\",\"faults\":[\"typical_prompt\"]}"; done; echo
hold() { curl -fsS -o /dev/null -X POST "$B/v1/inspect?ws=demo" -H 'content-type: application/json' -d "$1"; }
hold '{"tool":"send_email","agent_id":"gtm-agent","recipient":{"name":"Dana Reyes","email":"dana.reyes.home@gmail.com","company":"Northwind Freight","company_domain":"northwind.example"},"provenance":{"to":"crm"},"subject":"Dispatch at Northwind","body":"Hi Dana,\nWorth a 15-minute call next week about dispatch?\n- Ashwin"}'
hold '{"tool":"send_email","agent_id":"gtm-agent","recipient":{"name":"Dana Reyes","email":"dana@northwind.example","company":"Northwind Freight","company_domain":"northwind.example"},"provenance":{"to":"crm"},"subject":"Dispatch at Northwind","body":"Hi Dana,\nHere is a two-minute overview: https://trk-shortlink.example/nw-dispatch\nWorth a 15-minute call next week?\n- Ashwin"}'
curl -fsS "$B/v1/workspace?ws=demo"; echo
