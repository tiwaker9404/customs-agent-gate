"""The eight-week sample: it loads with this week's dates, its record verifies, it can't be changed, and a
judge's copy can be used and put back."""
from datetime import timedelta

from fastapi.testclient import TestClient

from customs import clock, db, sample
from customs.api import create_app
from customs.audit import AuditLog
from customs.workspaces import Workspaces


def setup(monkeypatch):
    monkeypatch.setenv("CUSTOMS_OWNER_WORKSPACE", "own_test")
    engine = db.make_engine("sqlite://")
    spaces = Workspaces(engine)
    return spaces, TestClient(create_app(spaces))


def test_dates_move_by_whole_days():
    last = max(sample._aware(r["created_at"]) for r in sample.dataset()["tables"]["runs"])
    for days in (-0.5, 0, 3, 7, 10, 30):
        with clock.at(last + timedelta(days=days)):
            d = sample.week_shift()
        assert 0 <= days - d.days < 1


def test_text_dates_move_once():
    s = "on 2026-11-28; at 2026-11-24T21:16:03.5+00:00 and 2026-11-24 21:16:03"
    assert sample._shift_text(s, timedelta(days=7)) == \
        "on 2026-12-05; at 2026-12-01T21:16:03.500000+00:00 and 2026-12-01 21:16:03"


def test_sample_loads_and_is_read_only(monkeypatch):
    spaces, c = setup(monkeypatch)
    out = c.post("/v1/admin/sample", headers={"x-workspace": "own_test"}).json()
    assert out["sample"] > 200 and out["judge-garry"] == out["sample"]
    assert AuditLog(spaces.engine, "sample").verify()[0]
    h = {"x-workspace": "sample"}
    info = c.get("/v1/workspace", headers=h).json()
    assert info["kind"] == "sample" and info["guide"]["tour"] == "sample"
    runs = c.get("/v1/runs", headers=h).json()
    assert runs["total"] == out["sample"] and runs["week"]["runs"] > 0 and runs["runs"][0]["no"] == runs["total"]
    page2 = c.get("/v1/runs", headers=h, params={"before": runs["runs"][-1]["filed_at"]}).json()
    assert page2["runs"][0]["no"] == runs["runs"][-1]["no"] - 1
    r = c.post("/v1/runs", headers=h, json={"target": "demo", "faults": []})
    assert r.status_code == 403 and "sample" in r.json()["detail"]
    assert c.post("/v1/policy/preview", headers=h, content=c.get("/v1/policy", headers=h).text).status_code == 200
    assert len(c.get("/v1/policy/versions", headers=h).json()) == 8


def test_judge_workspace_runs_and_starts_over(monkeypatch):
    spaces, c = setup(monkeypatch)
    c.post("/v1/admin/sample", headers={"x-workspace": "own_test"})
    h = {"x-workspace": "judge-gaurav"}
    info = c.get("/v1/workspace", headers=h).json()
    assert info["kind"] == "judge" and info["guide"]["name"] == "Gaurav Srivastava" and info["guide"]["focus"]
    before = c.get("/v1/runs", headers=h).json()["total"]
    assert c.post("/v1/runs", headers=h, json={"target": "demo", "faults": ["invent_fact"]}).status_code == 200
    assert c.get("/v1/runs", headers=h).json()["total"] == before + 1
    assert c.post("/v1/workspace/start-over", headers=h).json()["started_over"]
    assert c.get("/v1/runs", headers=h).json()["total"] == before
    assert c.get("/v1/workspace", headers=h).json()["guide"]["name"] == "Gaurav Srivastava"
    assert c.post("/v1/workspace/start-over", headers={"x-workspace": "demo"}).status_code == 400
    assert [j["workspace"] for j in c.get("/v1/judges").json()][0] == "judge-peter"


def test_only_the_owner_loads_samples(monkeypatch):
    _, c = setup(monkeypatch)
    assert c.post("/v1/admin/sample").status_code == 403
