"""The value counts come from the record."""
from tests.test_api import client, new_ws  # noqa: F401


def test_value_counts_what_was_stopped_and_the_money_that_did_not_move(client):  # noqa: F811
    ws = new_ws(client)
    client.post(f"/v1/support/runs?ws={ws}", json={"ticket": "damaged", "faults": ["over_refund"]})
    client.post(f"/v1/payables/runs?ws={ws}", json={"item": "clean", "faults": ["pay_twice"]})
    v = client.get(f"/v1/value?ws={ws}").json()
    assert v["actions_ruled"] >= 4 and v["stopped"]["denied"] >= 2
    assert v["money_stopped"] >= 2220 + 139 and v["by_agent"]["Support"]["deny"] >= 1
    assert v["reads"]["given"] >= 1
