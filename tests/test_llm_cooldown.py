import httpx

from customs.agent import llm as L


def test_a_failing_provider_is_skipped_for_a_while(monkeypatch):
    monkeypatch.setenv("A_KEY", "x")
    monkeypatch.setenv("B_KEY", "x")
    monkeypatch.delenv("CUSTOMS_OFFLINE", raising=False)
    L._COOLDOWN.clear()
    calls = []

    def slow(client, system, prompt):
        calls.append("a")
        raise httpx.ReadTimeout("slow")

    def fast(client, system, prompt):
        calls.append("b")
        return "draft"

    chain = lambda: [("a", "A_KEY", slow), ("b", "B_KEY", fast)]  # noqa: E731
    assert L.LLM(chain=chain).complete("s", "p") == "draft"
    assert L.LLM(chain=chain).complete("s", "p") == "draft"
    assert calls == ["a", "b", "b"]  # the second run didn't wait on the slow one
    L._COOLDOWN.clear()
