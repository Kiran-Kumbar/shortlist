import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch, profile_data):
    from jobagent import config, db

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    from jobagent import apply as ap
    monkeypatch.setattr(ap, "RUN_FILE", tmp_path / "apply_run.json")  # never read the real live run
    for f in (config.get_settings, db.get_engine, db._factory):
        f.cache_clear()
    db.init_db()
    from jobagent.finder import FetchResult, match_profile, store
    from jobagent.models import Profile
    from jobagent.sources import Company, RawJob

    s = db.new_session()
    p = Profile(slug="me", name="Me", data=profile_data)
    s.add(p)
    s.commit()
    store(s, [FetchResult(Company("Acme", "greenhouse", "a"), [RawJob(
        source="greenhouse", external_id="1", company="Acme", title="Full Stack Engineer", url="https://x",
        location="Bengaluru", description="Node.js NestJS PostgreSQL React TypeScript Docker AWS, 2+ years experience")])],
        lambda j: True)
    match_profile(s, p)
    s.close()
    from jobagent.web.app import app

    with TestClient(app) as c:
        yield c
    for f in (config.get_settings, db.get_engine, db._factory):
        f.cache_clear()


def test_queue_detail_and_approve(client):
    r = client.get("/?p=me")
    assert r.status_code == 200 and "Full Stack Engineer" in r.text and "Approve" in r.text
    assert client.get("/match/1").status_code == 200
    r = client.post("/match/1/status", data={"status": "approved", "back": "queue"}, follow_redirects=False)
    assert r.status_code == 303
    assert "tab=new" in r.headers["location"] and "msg=" in r.headers["location"]
    page = client.get("/?p=me&tab=approved").text
    assert 'Approved<span class="n">1</span>' in page and "Auto-apply 1" in page
    r = client.post("/match/1/status", data={"status": "applied", "notes": "via portal"})
    assert "via portal" in r.text and "applied" in r.text
    assert "approved -&gt; applied" in client.get("/activity?p=me").text or "approved -> applied" in client.get("/activity?p=me").text


def test_apply_routes(client, monkeypatch):
    from jobagent.web import app as web

    calls = []
    monkeypatch.setattr(web, "_spawn", calls.append)
    assert client.post("/match/1/apply", follow_redirects=False).status_code == 400  # not approved yet
    client.post("/match/1/status", data={"status": "approved"})
    r = client.post("/match/1/apply", follow_redirects=False)
    assert r.status_code == 303 and calls == [["--match", "1"]]
    assert client.post("/apply-all", data={"p": "me"}, follow_redirects=False).status_code == 303
    assert calls[-1] == ["-p", "me", "--auto"]
    assert client.get("/match/1/proof").status_code == 404
    assert "How Shortlist works" in client.get("/how?p=me").text


def test_bad_status_rejected(client):
    assert client.post("/match/1/status", data={"status": "hacked"}).status_code == 400
    assert client.get("/match/999").status_code == 404


def test_basic_auth(client, monkeypatch):
    from jobagent import config

    monkeypatch.setenv("DASHBOARD_PASSWORD", "pw")
    config.get_settings.cache_clear()
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("admin", "pw")).status_code == 200
    assert client.get("/health", auth=("admin", "pw")).json()["ok"]


def test_live_run_banner(client, tmp_path, monkeypatch):
    import json, os
    from jobagent import apply as ap
    ap.RUN_FILE.write_text(json.dumps({"pid": os.getpid(), "running": True, "total": 3, "index": 2,
        "current": {"id": 1, "company": "Acme", "title": "Dev"},
        "results": {"applied": 1, "skipped": 0, "timeout": 0, "closed": 0, "error": 0}}))
    r = client.get("/?p=me&tab=approved")
    assert "Applying now · 2 of 3" in r.text and 'http-equiv="refresh"' in r.text
    import jobagent.web.app as web
    assert client.post("/apply-all", data={"p": "me"}, follow_redirects=False).status_code == 409
