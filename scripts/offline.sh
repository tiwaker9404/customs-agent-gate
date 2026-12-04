#!/usr/bin/env bash
# Run Customs on this laptop with no network: the fictional company is served locally, the event companies are
# replayed from pages saved during a real run, drafts come from the template, and the rules decide every claim.
#   scripts/offline.sh            # http://127.0.0.1:8765
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=${PORT:-8765}
export CUSTOMS_OFFLINE=1 CUSTOMS_PUBLIC_URL="http://127.0.0.1:$PORT" CUSTOMS_ALLOW_PRIVATE_FETCH=1
python3 -c "import customs" 2>/dev/null || pip install -q -e .
python3 -m uvicorn customs.api:app --host 127.0.0.1 --port "$PORT" &
SERVER=$!
trap 'kill $SERVER' EXIT
for i in $(seq 1 30); do curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break; sleep 1; done
echo "Customs is running offline at http://127.0.0.1:$PORT  (Ctrl-C to stop)"
(command -v open >/dev/null && open "http://127.0.0.1:$PORT") 2>/dev/null || true
wait $SERVER
