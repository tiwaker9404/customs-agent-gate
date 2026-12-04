import httpx

from customs.sources import Sources


def site(status=200, body="<html><body></body></html>"):
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, text=body,
                                                                               headers={"content-type": "text/html"})))


def apify(items, seen=None):
    def h(req):
        if seen is not None:
            seen.append(req)
        return httpx.Response(201, json=items)
    return httpx.Client(transport=httpx.MockTransport(h))


def test_blocked_page_is_read_through_apify(monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "apify_t")
    seen = []
    s = Sources(site(403))
    s.apify_http = apify([{"markdown": "# Acme\nAcme is hiring 4 dispatchers.", "metadata": {"url": "https://acme.example/"}}], seen)
    ev = s.page("https://acme.example/")
    assert "hiring 4 dispatchers" in ev.text and ev.kind == "web"
    assert seen[0].headers["authorization"] == "Bearer apify_t" and "rag-web-browser" in str(seen[0].url)


def test_javascript_shell_falls_back(monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "t")
    s = Sources(site(200, "<html><body><div id=root></div></body></html>"))
    s.apify_http = apify([{"markdown": "Rendered: " + "fleet safety " * 30}])
    assert s.page("https://spa.example/").text.startswith("Rendered:")


def test_without_a_token_the_error_stands(monkeypatch):
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    s = Sources(site(403))
    try:
        s.page("https://acme.example/")
    except httpx.HTTPStatusError:
        pass
    else:
        raise AssertionError("expected the 403 to surface")


def test_normal_pages_skip_apify(monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "t")
    s = Sources(site(200, "<html><body><p>" + "Real content. " * 30 + "</p></body></html>"))
    s.apify_http = None  # would raise if used without a network
    assert "Real content" in s.page("https://ok.example/").text
