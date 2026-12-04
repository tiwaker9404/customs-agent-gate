#!/bin/sh
# Keys Customs must keep across restarts: the fingerprint key (one-way IDs for people; changing it orphans every
# record about them), the signing key for clearances, and the session secret. Set them yourself, or the first
# start writes random ones to /data/keys.env (a volume) and every later start reuses them.
set -e
KEYS=/data/keys.env
if [ -z "$CUSTOMS_SUBJECT_KEY" ] || [ -z "$CUSTOMS_SIGNING_KEY" ] || [ -z "$CUSTOMS_SESSION_SECRET" ]; then
  if [ ! -f "$KEYS" ]; then
    umask 077
    python - > "$KEYS" <<'PY'
import secrets
print(f"CUSTOMS_SUBJECT_KEY={secrets.token_hex(32)}")
print(f"CUSTOMS_SIGNING_KEY={secrets.token_hex(32)}")
print(f"CUSTOMS_SESSION_SECRET={secrets.token_hex(32)}")
print(f"CUSTOMS_PII_KEY={secrets.token_hex(32)}")
PY
    echo "[customs] generated keys in $KEYS (keep this volume; back it up)"
  fi
  while IFS='=' read -r k v; do
    eval "cur=\${$k:-}"
    [ -z "$cur" ] && export "$k=$v"
  done < "$KEYS"
fi
exec "$@"
