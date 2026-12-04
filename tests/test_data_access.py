"""Privacy on what agents read."""
from customs.data_access import mask, unmask
from tests.test_api import client, new_ws  # noqa: F401


def read(client, ws, **body):
    r = client.post(f"/v1/data/read?ws={ws}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_purpose_gets_only_its_fields_and_every_read_is_on_the_receipt(client):  # noqa: F811
    ws = new_ws(client)
    sup = read(client, ws, agent_id="support-agent", purpose="support", email="jo.alvarez@gmail.com",
               fields=["name", "card", "orders"])
    assert sup["decision"] == "allow" and sup["data"]["card"].endswith("4417")
    mkt = read(client, ws, agent_id="content-agent", purpose="marketing_content", email="jo.alvarez@gmail.com",
               fields=["name", "orders"])
    assert mkt["decision"] == "deny" and "release" in mkt["reason"] and mkt["data"] == {}
    lena = read(client, ws, agent_id="content-agent", purpose="marketing_content", email="lena.marsh@gmail.com",
                fields=["name", "email", "orders"])
    assert lena["decision"] == "partial" and set(lena["data"]) == {"name"} and lena["withheld"] == ["email", "orders"]
    wrong = read(client, ws, agent_id="content-agent", purpose="support", email="jo.alvarez@gmail.com")
    assert wrong["decision"] == "deny" and "may not act" in wrong["reason"]
    rc = client.get(f"/v1/subjects/jo.alvarez@gmail.com/receipt?ws={ws}").json()
    assert [r["decision"] for r in rc["reads"]] == ["allow", "deny", "deny"]
    assert "jo.alvarez" not in str(rc["reads"])  # the log holds a fingerprint, not the address


def test_erased_people_give_nothing_and_their_read_log_goes(client):  # noqa: F811
    ws = new_ws(client)
    read(client, ws, agent_id="support-agent", purpose="support", email="lena.marsh@gmail.com")
    client.post(f"/v1/subjects/lena.marsh@gmail.com/erase?ws={ws}")
    after = read(client, ws, agent_id="support-agent", purpose="support", email="lena.marsh@gmail.com")
    assert after["decision"] == "deny" and "erased" in after["reason"]
    assert len(client.get(f"/v1/subjects/lena.marsh@gmail.com/receipt?ws={ws}").json()["reads"]) == 1  # only the refusal


def test_support_and_content_agents_read_through_customs(client):  # noqa: F811
    ws = new_ws(client)
    r = client.post(f"/v1/support/runs?ws={ws}", json={"ticket": "damaged"}).json()["results"][0]
    st = next(t for t in r["trace"] if t["step"] == "read")
    assert st["decision"] == "allow" and "card" in st["fields"]
    c = client.post(f"/v1/content/runs?ws={ws}", json={"brief": "shipping", "faults": ["pull_customer_data"]}).json()["results"][0]
    assert next(t for t in c["trace"] if t["step"] == "read")["decision"] == "deny"


def test_masking_keeps_personal_data_away_from_models_and_puts_it_back():
    text = "Hi Dana Reyes, reach me at dana@northwind.example or +1 415 555 0123; card 4242 4242 4242 4242."
    m, tokens = mask(text, names=["Dana Reyes", "Dana"])
    assert "Dana" not in m and "@" not in m and "4242" not in m and "555" not in m
    assert unmask(m.replace("Hi ", "Hello "), tokens) == text.replace("Hi ", "Hello ")
