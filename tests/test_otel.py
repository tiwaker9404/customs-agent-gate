import json

import httpx

from customs import otel

RUN = {
    "run_id": "abc123", "company": "Kestrel Parcel", "decision": "deny", "attempts": 1, "seconds": 4.0,
    "filed_at": "2026-12-04T10:00:04+00:00", "provider": "groq",
    "trace": [
        {"step": "research", "sources": ["https://k.example/"], "fit": 30},
        {"step": "draft", "model": "openai/gpt-oss-120b", "facts_offered": ["Raised a Series C."], "faults_injected": [],
         "model_errors": []},
        {"step": "send_email", "action_id": "a1", "decision": "deny", "latency_ms": 3.5,
         "inspectors": {"taint": "deny", "claims": "clear"}, "reasons": ["cc came from fetched web content"]},
        {"step": "crm_upsert", "action_id": "a2", "decision": "clear", "latency_ms": 1.0, "inspectors": {}, "reasons": []},
    ],
    "outcome": [{"check": "The CRM shows the update", "status": "failed", "detail": "not there"}],
}


def spans(body):
    return {s["name"]: s for s in body["resourceSpans"][0]["scopeSpans"][0]["spans"]}


def attrs(span):
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_run_becomes_one_trace_with_a_span_per_ruling():
    s = spans(otel.to_otlp(RUN, "judge", 3))
    root = s["invoke_agent gtm-agent"]
    assert {x["traceId"] for x in s.values()} == {root["traceId"]} and len(root["traceId"]) == 32
    assert all(x["parentSpanId"] == root["spanId"] for n, x in s.items() if x is not root)
    deny = s["execute_tool send_email"]
    a = attrs(deny)
    assert a["gen_ai.operation.name"] == "execute_tool" and a["customs.decision"] == "deny"
    assert a["customs.inspector.taint"] == "deny" and deny["status"]["code"] == 2
    assert s["execute_tool crm_upsert"]["status"]["code"] == 1
    assert attrs(s["chat openai/gpt-oss-120b"])["gen_ai.request.model"] == "openai/gpt-oss-120b"
    r = attrs(root)
    assert r["customs.policy_version"] == "3" and r["customs.readback_failed"] is True
    assert root["status"]["code"] == 2 and root["events"][0]["name"] == "customs.readback"
    assert int(root["endTimeUnixNano"]) - int(root["startTimeUnixNano"]) == 4_000_000_000
    assert json.dumps(otel.to_otlp(RUN)) == json.dumps(otel.to_otlp(RUN))  # same run, same ids


def test_export_posts_otlp_with_configured_headers(monkeypatch):
    got = {}

    def handler(req):
        got["url"], got["auth"], got["body"] = str(req.url), req.headers.get("authorization"), json.loads(req.content)
        return httpx.Response(200)

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://otlp.example/")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer k")
    otel.export(RUN, client=httpx.Client(transport=httpx.MockTransport(handler)), wait=True)
    assert got["url"] == "https://otlp.example/v1/traces" and got["auth"] == "Bearer k"
    assert got["body"]["resourceSpans"]


def test_langsmith_shortcut(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "langsmith")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    assert not otel.enabled()
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls")
    url, headers = otel._target()
    assert url == "https://api.smith.langchain.com/otel/v1/traces" and headers["x-api-key"] == "ls"


def test_exporter_failure_never_raises(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://otlp.example")

    def boom(req):
        raise httpx.ConnectError("down")

    otel.export(RUN, client=httpx.Client(transport=httpx.MockTransport(boom)), wait=True)


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert not otel.enabled()
    otel.export(RUN)  # no-op
