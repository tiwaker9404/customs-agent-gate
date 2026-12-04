# Streaming the record to Splunk, Datadog or your own endpoint

Every entry in a workspace's record (each ruling, rule change, read of personal data, erasure, approval and
read-back) can be pushed to the log store your security team already watches. Customs sends them in order, signed,
and retries until they land.

## Turn it on

It's a rule, so turning it on, or pointing it somewhere else, is a versioned change with an author and a note:

```yaml
audit_export:
  url: https://siem.example.com/customs   # https; internal addresses only when self-hosted with CUSTOMS_EXPORT_ALLOW_PRIVATE=1
  format: customs                         # customs | splunk | datadog
  batch: 20                               # entries per request (1 to 100)
  max_attempts: 8                         # then the batch is set aside and export moves on
  include: []                             # only these kinds (deny, hold, policy_change, data_read ...); empty: all
```

Then get the signing secret (shown once; asking again replaces it), and save the receiver's token if it needs one:

```bash
curl -X POST "$CUSTOMS/v1/audit/export/secret?ws=$WS" -H 'content-type: application/json' \
     -d '{"auth": "<Splunk HEC token or Datadog API key>"}'
```

The token is sent as the receiver's auth header and never shown again. Neither is kept in the rules.

`GET /v1/audit/export` says how far delivery has got (`delivered_through`, `behind`), the last error, and any
batches set aside. `POST /v1/audit/export/replay?from_seq=N` sends again from entry N (after an outage, or to
backfill a new receiver). `POST /v1/audit/export/test` sends what's due now and reports the result.

## What arrives

`format: customs` posts:

```json
{"workspace": "ws_...", "events": [
  {"id": "ws_...:42", "seq": 42, "action_id": "...", "decision": "deny", "at": "2026-12-04T17:02:11Z",
   "hash": "...", "prev_hash": "...", "record": {"action": {...}, "verdict": {...}}}
]}
```

- `id` is unique per entry: de-duplicate on it, since delivery is at least once.
- `hash` and `prev_hash` are the chain: each entry's hash is SHA-256 of the previous hash plus the entry, so your
  copy can be checked against Customs' `GET /v1/audit/verify`, and a gap or edit shows.
- No personal data: people appear as one-way fingerprints (`subj_...`), message text as a digest.

Headers on every request:

| Header | |
|---|---|
| `Customs-Signature` | `t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>` |
| `Customs-Delivery` | a new id per attempt |
| `Customs-Events` | first and last event id in the batch |

## Check the signature

```python
import hashlib, hmac, time

def verify(secret: str, body: bytes, header: str, tolerance_s: int = 300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    t = int(parts["t"])
    if abs(time.time() - t) > tolerance_s:  # an old request replayed
        return False
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, parts["v1"])
```

Use the raw body as received, before parsing it. `customs.export.verify` is the same function.

## Splunk (HTTP Event Collector)

1. Settings > Data inputs > HTTP Event Collector > New Token. Source type: `customs:audit` (or leave automatic).
2. Rules: `url: https://<your-splunk>:8088/services/collector/event`, `format: splunk`.
3. Save the token: `POST /v1/audit/export/secret` with `{"auth": "<HEC token>"}`. It's sent as
   `Authorization: Splunk <token>`.

Each entry arrives as one HEC event with `time` set to the ruling's time, `host` set to the workspace and the entry
under `event`. Search: `sourcetype="customs:audit" event.decision=deny`.

## Datadog (Logs intake)

1. Organization settings > API keys > New key.
2. Rules: `url: https://http-intake.logs.datadoghq.com/api/v2/logs` (use your site's host, e.g.
   `http-intake.logs.datadoghq.eu`), `format: datadog`.
3. Save the key: `POST /v1/audit/export/secret` with `{"auth": "<API key>"}`. It's sent as `DD-API-KEY`.

Each entry is a log with `ddsource:customs`, `service:customs`, tags `workspace:<id>` and `decision:<ruling>`, and the
entry as JSON in `message`. Add a JSON pipeline on `message` to facet on `decision` or `record.action.tool`.

## When the receiver is down

A failed request (an error status, a timeout, a refused address) is retried after 2, 4, 8 ... seconds, at most five
minutes apart. After `max_attempts` the batch is set aside, listed in `GET /v1/audit/export` with its entry numbers
and the error, and export moves on, so one bad batch never stops the rest. Replay it once the receiver is back.
Export runs on a background thread: it never slows or changes a ruling. The record in Customs is the source of truth;
the export is a copy.
