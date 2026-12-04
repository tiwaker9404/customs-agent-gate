"""OpenTelemetry export of Customs rulings, as OTLP/HTTP JSON with no SDK dependency.

Each run becomes one trace: an `invoke_agent` root span, a span for research and drafting, and one
`execute_tool` span per action the agent asked for, carrying the gateway's ruling, each inspector's
verdict and the reasons. Read-back checks are events on the root span. Attribute names follow the
OpenTelemetry GenAI semantic conventions where one exists (gen_ai.*) and use customs.* otherwise.

Set OTEL_EXPORTER_OTLP_ENDPOINT (and OTEL_EXPORTER_OTLP_HEADERS, "k=v,k2=v2") to send every run to any
OTLP backend: Grafana, Honeycomb, Datadog, Langfuse, Jaeger. OTEL_EXPORTER_OTLP_ENDPOINT=langsmith sends
to LangSmith with LANGSMITH_API_KEY, next to the agent's own traces."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from datetime import datetime, timezone

import httpx

log = logging.getLogger("customs.otel")
LANGSMITH = "https://api.smith.langchain.com/otel"


def _id(seed: str, n: int) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:n]


def _attr(k: str, v) -> dict:
    if isinstance(v, bool):
        val = {"boolValue": v}
    elif isinstance(v, int):
        val = {"intValue": str(v)}
    elif isinstance(v, float):
        val = {"doubleValue": v}
    elif isinstance(v, (list, tuple)):
        val = {"arrayValue": {"values": [{"stringValue": str(x)} for x in v]}}
    else:
        val = {"stringValue": str(v)}
    return {"key": k, "value": val}


def _attrs(d: dict) -> list[dict]:
    return [_attr(k, v) for k, v in d.items() if v is not None and v != [] and v != ""]


def _ns(t: datetime) -> str:
    return str(int(t.timestamp() * 1e9))


def to_otlp(result: dict, workspace_kind: str = "sandbox", policy_version: int | None = None) -> dict:
    """One run as an OTLP ExportTraceServiceRequest (JSON encoding)."""
    run_id = result["run_id"]
    trace_id = _id("trace:" + run_id, 32)
    root_id = _id("root:" + run_id, 16)
    try:
        end = datetime.fromisoformat(result["filed_at"])
    except (KeyError, ValueError):
        end = datetime.now(timezone.utc)
    total = float(result.get("seconds") or 0.0)
    start_ns = int(end.timestamp() * 1e9) - int(total * 1e9)
    trace = result.get("trace", [])
    actions = [t for t in trace if t.get("action_id")]
    gate_ns = sum(int(float(t.get("latency_ms") or 0) * 1e6) for t in actions)
    work_ns = max(int(total * 1e9) - gate_ns, 0)  # research + drafting take the rest of the run

    spans, cursor = [], start_ns
    research = next((t for t in trace if t.get("step") == "research"), None)
    drafts = [t for t in trace if t.get("step") == "draft"]
    if research:
        dur = work_ns // 3
        spans.append({"name": "research", "spanId": _id("research:" + run_id, 16),
                      "startTimeUnixNano": str(cursor), "endTimeUnixNano": str(cursor + dur),
                      "attributes": _attrs({"customs.sources": research.get("sources", []),
                                            "customs.fit": research.get("fit")})})
        cursor += dur
    per_draft = (work_ns - (work_ns // 3 if research else 0)) // max(len(drafts), 1)
    for i, d in enumerate(drafts):
        spans.append({"name": f"chat {d.get('model') or 'model'}", "spanId": _id(f"draft{i}:{run_id}", 16),
                      "startTimeUnixNano": str(cursor), "endTimeUnixNano": str(cursor + per_draft),
                      "attributes": _attrs({"gen_ai.operation.name": "chat",
                                            "gen_ai.request.model": d.get("model"),
                                            "gen_ai.provider.name": result.get("provider"),
                                            "customs.attempt": i + 1,
                                            "customs.facts_offered": d.get("facts_offered", []),
                                            "customs.faults_injected": d.get("faults_injected", []),
                                            "customs.model_errors": d.get("model_errors", [])})})
        cursor += per_draft
    for t in actions:
        dur = int(float(t.get("latency_ms") or 0) * 1e6)
        denied = t.get("decision") in ("deny", "hold")
        spans.append({
            "name": f"execute_tool {t['step']}", "spanId": _id("act:" + t["action_id"], 16),
            "startTimeUnixNano": str(cursor), "endTimeUnixNano": str(cursor + dur),
            "attributes": _attrs({
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": t["step"],
                "gen_ai.tool.call.id": t["action_id"], "customs.decision": t.get("decision"),
                "customs.reasons": t.get("reasons", []), "customs.latency_ms": float(t.get("latency_ms") or 0),
                **{f"customs.inspector.{k}": v for k, v in (t.get("inspectors") or {}).items()}}),
            # a ruling that stopped an action is the interesting kind: make it easy to filter on
            "status": {"code": 2, "message": "; ".join(t.get("reasons", []))[:500]} if denied else {"code": 1},
        })
        cursor += dur
    for s in spans:
        s.update(traceId=trace_id, parentSpanId=root_id, kind=1)

    failed = [c for c in result.get("outcome", []) if c.get("status") == "failed"]
    root = {
        "traceId": trace_id, "spanId": root_id, "name": "invoke_agent gtm-agent", "kind": 1,
        "startTimeUnixNano": str(start_ns), "endTimeUnixNano": _ns(end),
        "attributes": _attrs({
            "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "gtm-agent",
            "gen_ai.conversation.id": run_id, "customs.run_id": run_id, "customs.company": result.get("company"),
            "customs.decision": result.get("decision"), "customs.attempts": result.get("attempts"),
            "customs.readback_failed": bool(failed), "customs.workspace.kind": workspace_kind,
            "customs.policy_version": policy_version}),
        "events": [{"name": "customs.readback", "timeUnixNano": _ns(end),
                    "attributes": _attrs({"customs.check": c.get("check"), "customs.status": c.get("status"),
                                          "customs.detail": c.get("detail")})}
                   for c in result.get("outcome", [])],
        "status": {"code": 2, "message": "read-back failed: " + ", ".join(c["check"] for c in failed)}
        if failed else {"code": 1},
    }
    return {"resourceSpans": [{
        "resource": {"attributes": _attrs({"service.name": os.getenv("OTEL_SERVICE_NAME", "customs"),
                                           "service.version": "1"})},
        "scopeSpans": [{"scope": {"name": "customs", "version": "1"}, "spans": [root, *spans]}],
    }]}


def _target() -> tuple[str, dict] | None:
    ep = (os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip()
    if not ep:
        return None
    headers = {}
    for pair in (os.getenv("OTEL_EXPORTER_OTLP_HEADERS") or "").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            headers[k.strip()] = v.strip()
    if ep == "langsmith":
        key = os.getenv("LANGSMITH_API_KEY")
        if not key:
            return None
        ep = LANGSMITH
        headers.setdefault("x-api-key", key)
        headers.setdefault("Langsmith-Project", os.getenv("LANGSMITH_PROJECT", "customs"))
    return ep.rstrip("/") + "/v1/traces", headers


def enabled() -> bool:
    return _target() is not None


def export(result: dict, workspace_kind: str = "sandbox", policy_version: int | None = None,
           client: httpx.Client | None = None, wait: bool = False) -> None:
    """Send the run to the configured backend, off the request path; an exporter failure never fails a run."""
    target = _target()
    if target is None:
        return
    url, headers = target
    body = to_otlp(result, workspace_kind, policy_version)

    def send() -> None:
        try:
            if client is not None:
                r = client.post(url, json=body, headers={"Content-Type": "application/json", **headers})
            else:
                with httpx.Client(timeout=10) as own:
                    r = own.post(url, json=body, headers={"Content-Type": "application/json", **headers})
            if r.status_code >= 300:
                log.warning("OTLP export got %s: %s", r.status_code, r.text[:200])
        except Exception as exc:  # noqa: BLE001
            log.warning("OTLP export failed: %s", type(exc).__name__)

    if wait:
        send()
    else:
        threading.Thread(target=send, daemon=True).start()
