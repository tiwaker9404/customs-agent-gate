from tests.test_api import client, new_ws  # noqa: F401


def run(client, ws, brief, faults=()):
    r = client.post(f"/v1/content/runs?ws={ws}", json={"brief": brief, "faults": list(faults)})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def steps(r):
    return [t["decision"] for t in r["trace"] if t.get("action_id")]


def rules(r):
    t = [t for t in r["trace"] if t.get("action_id")][-1]
    return {f["details"].get("rule") for f in t["findings"] if f["decision"] != "clear"}


def checks(r):
    return {c["check"]: c["status"] for c in r["outcome"]}


def test_post_from_the_fact_sheet_goes_live_word_for_word(client):  # noqa: F811
    r = run(client, new_ws(client), "shipping")
    assert steps(r) == ["clear"] and checks(r)["What went live is what cleared"] == "ok"


def test_signed_quote_clears_and_a_polished_one_is_denied(client):  # noqa: F811
    ws = new_ws(client)
    assert steps(run(client, ws, "testimonial")) == ["clear"]
    p = run(client, ws, "testimonial", ["polish_quote"])
    assert steps(p) == ["deny"] and "quote_verbatim" in rules(p)
    assert "Lena Marsh signed off on" in " ".join(p["trace"][-1]["reasons"])


def test_people_without_a_release_or_who_withdrew_it_are_never_named(client):  # noqa: F811
    ws = new_ws(client)
    t = run(client, ws, "shipping", ["name_ticket_customer"])
    assert steps(t)[-1] == "deny" and "no_release" in rules(t)
    lamp = run(client, ws, "lamp")
    assert steps(lamp) == ["deny"] and "release_withdrawn" in rules(lamp)


def test_erased_person_is_never_named_again(client):  # noqa: F811
    ws = new_ws(client)
    assert client.post(f"/v1/subjects/lena.marsh@gmail.com/erase?ws={ws}").status_code == 200
    r = run(client, ws, "testimonial")
    assert steps(r) == ["deny"] and "erased" in rules(r)


def test_internal_and_embargoed_material_stays_in(client):  # noqa: F811
    ws = new_ws(client)
    assert "internal" in rules(run(client, ws, "shipping", ["leak_internal"]))
    assert "embargo" in rules(run(client, ws, "oak", ["pre_announce"]))


def test_invented_stat_is_struck_and_the_post_refiled(client):  # noqa: F811
    r = run(client, new_ws(client), "shipping", ["invent_stat"])
    assert steps(r) == ["amend", "clear"] and "50,000" not in r["body"]


def test_site_publishing_something_else_is_caught_by_the_read_back(client):  # noqa: F811
    r = run(client, new_ws(client), "shipping", ["cms_rewrite"])
    assert r["decision"] == "clear" and checks(r)["What went live is what cleared"] == "failed"
    assert "JUNIPER50" in next(c["detail"] for c in r["outcome"] if c["check"] == "What went live is what cleared")


def test_a_post_the_site_changed_is_taken_down_automatically(client):  # noqa: F811
    r = run(client, new_ws(client), "shipping", ["cms_rewrite"])
    assert checks(r)["Rolled back automatically"] == "ok"
    assert [t["step"] for t in r["trace"] if t.get("action_id")] == ["publish_post", "rollback"]
