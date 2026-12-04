"""Signed clearances: a token a downstream tool can check before it acts.

When Customs clears an action it signs a short-lived statement of exactly what it cleared: which tool, for
which recipient, with which text, under which rules. The mail service, CRM webhook or payment step verifies
the signature with Customs' public key (served at /.well-known/customs-keys.json) and compares the hashes
with what it is about to do. An agent that skips Customs, or changes the email after it cleared, has no
valid token for what it's sending, so the tool can refuse on its own, without trusting the agent.

Ed25519. The key comes from CUSTOMS_SIGNING_KEY (64 hex chars). Without it, it is derived from CUSTOMS_SUBJECT_KEY
(fine for a demo; a production deployment logs an error, since the two should never depend on each other).

Rotation: put the new key in CUSTOMS_SIGNING_KEY and the old ones in CUSTOMS_SIGNING_KEYS_PREVIOUS (comma-separated
hex, or the word `derived` for the key that came from CUSTOMS_SUBJECT_KEY). New tokens are signed with the new key;
the JWKS lists every key by its `kid`, and a token is checked with the key its header names, so clearances already
issued keep verifying until they expire and erasure certificates keep verifying for good. Drop an old key from the
list once nothing signed with it matters any more."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

TTL_S = int(os.getenv("CUSTOMS_CLEARANCE_TTL_S", "900"))


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sha(text: str | None) -> str | None:
    return hashlib.sha256(text.encode()).hexdigest() if text is not None else None


def args_sha(args: dict | None) -> str:
    return hashlib.sha256(json.dumps(args or {}, sort_keys=True, default=str).encode()).hexdigest()


def _derived_seed() -> bytes:
    return hashlib.sha256(b"customs-signing:" + os.getenv("CUSTOMS_SUBJECT_KEY", "dev-only-subject-key").encode()).digest()


def _seed(value: str) -> bytes:
    return _derived_seed() if value.strip().lower() == "derived" else bytes.fromhex(value.strip())


def _key() -> Ed25519PrivateKey:
    """The key new tokens are signed with."""
    seed = os.getenv("CUSTOMS_SIGNING_KEY")
    return Ed25519PrivateKey.from_private_bytes((_seed(seed) if seed else _derived_seed())[:32])


def is_derived() -> bool:
    """True when the signing key isn't its own secret (it comes from CUSTOMS_SUBJECT_KEY)."""
    seed = os.getenv("CUSTOMS_SIGNING_KEY", "")
    return not seed or seed.strip().lower() == "derived"


def _pub(k: Ed25519PrivateKey) -> bytes:
    return k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _kid(pub: bytes) -> str:
    return _b64(hashlib.sha256(pub).digest()[:8])


def public_keys() -> dict[str, bytes]:
    """Every key a token may have been signed with, current first: {kid: raw public key}."""
    out = {_kid(_pub(_key())): _pub(_key())}
    for v in filter(None, (os.getenv("CUSTOMS_SIGNING_KEYS_PREVIOUS") or "").split(",")):
        pub = _pub(Ed25519PrivateKey.from_private_bytes(_seed(v)[:32]))
        out.setdefault(_kid(pub), pub)
    return out


def key_id() -> str:
    return _kid(public_bytes())


def public_bytes() -> bytes:
    return _pub(_key())


def jwks() -> dict:
    """The public keys in JWK form (OKP / Ed25519), current first, so any JOSE library can verify a token by kid."""
    return {"keys": [{"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "use": "sig", "kid": kid, "x": _b64(pub)}
                     for kid, pub in public_keys().items()]}


def _check(token: str, public_key: bytes | None) -> dict:
    """Verify the signature with the key the header names (or the one given). Raises on any failure."""
    h, c, sig = token.split(".")
    if public_key is None:
        kid = json.loads(_unb64(h)).get("kid")
        keys = public_keys()
        public_key = keys.get(kid) if kid else public_bytes()
        if public_key is None:
            raise ValueError("unknown key")
    Ed25519PublicKey.from_public_bytes(public_key).verify(_unb64(sig), f"{h}.{c}".encode())
    return json.loads(_unb64(c))


def clearance(action, verdict) -> str:
    """A compact JWS (EdDSA) stating what was cleared. Personal data is hashed, never included."""
    now = int(time.time())
    email = action.recipient.email.lower() if action.recipient else None
    claims = {"iss": "customs", "sub": verdict.action_id, "iat": now, "exp": now + TTL_S,
              "tool": action.tool, "agent": action.agent_id, "decision": verdict.decision.value,
              "policy": verdict.policy_version.split("@")[-1], "to": sha(email),
              "subject": sha(action.subject), "body": sha(action.body), "args": args_sha(action.args)}
    if action.actor:  # who it was done for, hashed like every other personal field, and how many hands it passed
        claims["actor"] = sha(action.actor.strip().lower())
        claims["chain"] = sha("|".join(x.strip().lower() for x in action.delegation)) if action.delegation else None
    header = {"alg": "EdDSA", "typ": "JWT", "kid": key_id()}
    signing_input = _b64(json.dumps(header, separators=(",", ":")).encode()) + "." + \
        _b64(json.dumps(claims, separators=(",", ":")).encode())
    return signing_input + "." + _b64(_key().sign(signing_input.encode()))


def verify(token: str, *, tool: str | None = None, to: str | None = None, subject: str | None = None,
           body: str | None = None, args: dict | None = None, actor: str | None = None,
           public_key: bytes | None = None, now: float | None = None) -> dict:
    """Check a clearance against what is about to run. Returns {"ok", "reason", "claims"}."""
    try:
        claims = _check(token, public_key)
    except (ValueError, TypeError, InvalidSignature):
        return {"ok": False, "reason": "The signature doesn't check out: this wasn't cleared by Customs.", "claims": None}
    problems = []
    if (now or time.time()) > claims.get("exp", 0):
        problems.append("the clearance has expired")
    if claims.get("decision") != "clear":
        problems.append(f"the ruling was {claims.get('decision')}, not clear")
    if tool is not None and claims.get("tool") != tool:
        problems.append(f"it cleared {claims.get('tool')}, not {tool}")
    if to is not None and claims.get("to") != sha(to.lower()):
        problems.append("it cleared a different recipient")
    if subject is not None and claims.get("subject") != sha(subject):
        problems.append("the subject differs from the one that cleared")
    if body is not None and claims.get("body") != sha(body):
        problems.append("the text differs from the text that cleared")
    if args is not None and claims.get("args") != args_sha(args):
        problems.append("the action arguments differ from what cleared")
    if actor is not None and claims.get("actor") != sha(actor.strip().lower()):
        problems.append("it was cleared for a different person")
    return {"ok": not problems, "reason": "; ".join(problems).capitalize() + "." if problems else "Matches what cleared.",
            "claims": claims}


def erasure_certificate(result: dict, *, workspace: str, chain_head: str | None = None) -> str:
    """Sign a verifiable GDPR Art. 17 erasure receipt (EdDSA JWT, no personal data)."""
    now = int(time.time())
    claims = {
        "iss": "customs",
        "typ": "erasure_certificate",
        "iat": now,
        "workspace": workspace,
        "subject_id": result.get("subject_id"),
        "verified_gone": bool(result.get("verified_gone")),
        "audit_chain_intact": bool(result.get("audit_chain_intact")),
        "chain_head": chain_head,
        "remaining": result.get("remaining", []),
        "counts": {
            "vault_rows_deleted": result.get("vault_rows_deleted", 0),
            "runs_redacted": result.get("runs_redacted", 0),
            "payments_redacted": result.get("payments_redacted", 0),
            "evidence_rows_deleted": result.get("evidence_rows_deleted", 0),
        },
        "connected_systems": result.get("connected_systems", []),
    }
    header = {"alg": "EdDSA", "typ": "customs-erasure+jwt", "kid": key_id()}
    signing_input = _b64(json.dumps(header, separators=(",", ":")).encode()) + "." +         _b64(json.dumps(claims, separators=(",", ":")).encode())
    return signing_input + "." + _b64(_key().sign(signing_input.encode()))


def verify_erasure_certificate(token: str, *, public_key: bytes | None = None) -> dict:
    """Verify a signed GDPR Art. 17 erasure certificate offline using Customs' Ed25519 public key."""
    try:
        claims = _check(token, public_key)
    except (ValueError, TypeError, InvalidSignature):
        return {"ok": False, "reason": "The signature doesn't check out.", "claims": None}
    if claims.get("typ") != "erasure_certificate":
        return {"ok": False, "reason": "This token is not an erasure certificate.", "claims": claims}
    if not claims.get("verified_gone"):
        return {"ok": False, "reason": "Certificate reports remaining data after sweep.", "claims": claims}
    return {"ok": True, "reason": "Verified GDPR Art. 17 erasure certificate.", "claims": claims}
