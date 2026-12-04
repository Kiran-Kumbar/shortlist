import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch, profile_data):
    from jobagent import config, db

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "")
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
        location="Bengaluru", description="Node.js NestJS PostgreSQL React TypeScript Docker AWS, 2+ years experience. "
        "Send your resume to careers@acme.io")])],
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
    assert r.status_code == 200 and "Full Stack Engineer" in r.text and "Not for me" in r.text
    assert client.get("/match/1").status_code == 200
    r = client.post("/match/1/status", data={"status": "approved", "back": "queue"}, follow_redirects=False)
    assert r.status_code == 303
    assert "tab=new" in r.headers["location"] and "msg=" in r.headers["location"]
    page = client.get("/?p=me&tab=approved").text
    assert 'Saved<span class="n">1</span>' in page and "Auto-apply" not in page and "Open at PC" not in page
    r = client.post("/match/1/status", data={"status": "applied", "notes": "via portal"})
    assert "via portal" in r.text and "applied" in r.text
    assert "approved -&gt; applied" in client.get("/activity?p=me").text or "approved -> applied" in client.get("/activity?p=me").text


def test_details_card_and_email_flow(client):
    page = client.get("/match/1").text
    assert "Your details" in page and 'data-copy="Test Person"' in page and "Open form at PC" not in page
    assert "careers@acme.io" in page  # address published in the post is offered
    assert client.post("/match/1/apply").status_code in (404, 405)  # autofill is gone
    r = client.post("/match/1/email", data={"to": "careers@acme.io"}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/emails?p=me").text
    assert "careers@acme.io" in page and "Drafts only for now" in page and "Application for Full Stack Engineer" in page
    r = client.post("/match/1/email", data={"to": "careers@acme.io"}, follow_redirects=False)
    assert "already" in r.headers["location"]  # never the same address twice
    r = client.post("/email/1/send", follow_redirects=False)
    assert "GMAIL_APP_PASSWORD" in r.headers["location"] or "Not%20sent" in r.headers["location"]
    client.post("/email/1", data={"subject": "Hi", "body": "Hello there"})
    assert "Hello there" in client.get("/emails?p=me").text
    client.post("/email/1/skip")
    assert "skipped" in client.get("/emails?p=me&tab=other").text
    assert "How Shortlist works" in client.get("/how?p=me").text


def test_bad_status_rejected(client):
    assert client.post("/match/1/status", data={"status": "hacked"}).status_code == 400
    assert client.get("/match/999").status_code == 404


def test_login_page_and_sessions(client, monkeypatch, tmp_path):
    from jobagent import config
    from jobagent.web import app as web

    monkeypatch.setattr(web, "ROOT", tmp_path)
    monkeypatch.setenv("DASHBOARD_PASSWORD", "test-pass-1")
    config.get_settings.cache_clear()
    r = client.get("/emails?tab=sent", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/emails%3Ftab%3Dsent"
    assert "WWW-Authenticate" not in r.headers  # no browser pop-up
    page = client.get("/login?next=/emails")
    assert page.status_code == 200 and 'name="password"' in page.text
    bad = client.post("/login", data={"username": "admin", "password": "nope", "next": "/"}, follow_redirects=False)
    assert "error=1" in bad.headers["location"] and "shortlist_session" not in bad.cookies
    assert client.post("/match/1/status", data={"status": "approved"}, follow_redirects=False).status_code == 303
    # phone and laptop both sign in and stay signed in
    from fastapi.testclient import TestClient
    phone = TestClient(web.app)
    for c in (client, phone):
        r = c.post("/login", data={"username": "admin", "password": "test-pass-1", "next": "/emails"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/emails"
    assert client.get("/").status_code == 200 and phone.get("/").status_code == 200
    assert "Log out" in client.get("/").text
    # outside links are ignored
    r = phone.post("/login", data={"username": "admin", "password": "test-pass-1", "next": "//evil.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    # logging out one device leaves the other signed in
    phone.get("/logout")
    assert phone.get("/", follow_redirects=False).status_code == 303
    assert client.get("/").status_code == 200
    # a new password signs every device out
    monkeypatch.setenv("DASHBOARD_PASSWORD", "changed")
    config.get_settings.cache_clear()
    assert client.get("/", follow_redirects=False).status_code == 303
    assert TestClient(web.app).get("/health", auth=("admin", "changed")).json()["ok"]



def test_form_answers_saved_once_and_filled_per_job(client):
    page = client.get("/answers?p=me").text
    assert "Form answers" in page and "What excites you about {company}?" in page
    job = client.get("/match/1").text
    assert "What excites you about Acme?" in job and "{company}" not in job.split("Form answers")[1].split("Job description")[0]
    assert "Empty, write it once" in job  # CTC is not in the profile, nothing invented
    # edit an answer, keep line breaks, and it is never regenerated
    import re
    aid = re.search(r'id="a(\d+)"[^>]*>\s*<input name="question" value="Expected fixed CTC"', page).group(1)
    r = client.post(f"/answer/{aid}", data={"question": "Expected fixed CTC", "answer": "12 LPA\r\nNegotiable  "},
                    follow_redirects=False)
    assert r.status_code == 303 and f"#a{aid}" in r.headers["location"]
    job = client.get("/match/1").text
    assert 'data-copy="12 LPA\nNegotiable"' in job
    client.post("/answers/add", data={"p": "me", "question": "Why {company}?", "answer": "I like {company}'s {role} work."})
    job = client.get("/match/1").text
    assert "Why Acme?" in job and "I like Acme&#39;s Full Stack Engineer work." in job
    assert client.post(f"/answer/{aid}/delete").status_code == 200
    assert "Expected fixed CTC" not in client.get("/answers?p=me").text
    assert client.post("/answers/add", data={"p": "me", "question": " "}).status_code == 400
