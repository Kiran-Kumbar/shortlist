from datetime import timedelta

import pytest

from jobagent import outreach as mail
from jobagent.details import details
from jobagent.finder import FetchResult, match_profile, store
from jobagent.models import Event, Match, Outreach, Profile, utcnow
from jobagent.sources import Company, RawJob

ACCOMMODATION = ("If you need a reasonable accommodation to participate in the application process, "
                 "please contact hr@rubrik.com.")


def test_find_emails_skips_accommodation_privacy_and_noreply():
    assert mail.find_emails(ACCOMMODATION) == []
    assert mail.find_emails("Questions about your data: privacy@x.com. Notifications from no-reply@x.com") == []
    assert mail.find_emails("logo@2x.png") == []
    text = "Interested? Write to anita@acme.io or send your CV to careers@acme.io."
    assert mail.find_emails(text) == ["careers@acme.io", "anita@acme.io"]


@pytest.fixture
def setup(session, profile_data, tmp_path, monkeypatch):
    from jobagent import config

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    profile_data.update(email="me@gmail.com", _resume_path=str(resume),
                        experience=[{"company": "Softco", "bullets": ["Built SaaS apps."]}],
                        apply={"phone": "+91 90000 00000", "city": "Pune", "notice_period": "15 days",
                               "willing_to_relocate": "Yes"})
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "")
    monkeypatch.setenv("GMAIL_USER", "")
    monkeypatch.setenv("COMPANIES_FILE", str(tmp_path / "none.yaml"))
    config.get_settings.cache_clear()
    p = Profile(slug="me", name="Test Person", data=profile_data)
    session.add(p)
    session.commit()
    jobs = [RawJob(source="greenhouse", external_id=str(i), company=f"Co{i}", title="Full Stack Engineer",
                   url=f"https://x/{i}", location="Bengaluru",
                   description=f"Node.js NestJS PostgreSQL React TypeScript Docker AWS, 2+ years. Apply: jobs@co{i}.com"
                   + (" " + ACCOMMODATION if i == 0 else ""))
            for i in range(3)]
    store(session, [FetchResult(Company("Co", "greenhouse", "c"), jobs)], lambda j: True)
    match_profile(session, p)
    yield session, p
    config.get_settings.cache_clear()


def test_compose_uses_only_profile_facts(setup):
    s, p = setup
    m = s.query(Match).first()
    subject, body = mail.compose(p.data, m)
    assert subject == "Application for Full Stack Engineer - Test Person"
    assert "currently at Softco" in body and "Notice period: 15 days" in body and "open to relocate" in body
    assert m.job.url in body and "+91 90000 00000" in body


def test_drafts_once_per_address_and_holds_without_password(setup):
    s, p = setup
    assert mail.draft_new(s, p, min_score=0) == 3
    assert mail.draft_new(s, p, min_score=0) == 0  # nothing twice
    assert {o.to_email for o in s.query(Outreach)} == {"jobs@co0.com", "jobs@co1.com", "jobs@co2.com"}
    out = mail.run_outreach(s, [p])
    assert out["sent"] == 0 and "GMAIL_APP_PASSWORD" in out["note"]
    assert all(o.status == "draft" for o in s.query(Outreach))


def test_sends_up_to_daily_limit(setup, monkeypatch):
    from jobagent import config

    s, p = setup
    mail.draft_new(s, p, min_score=0)
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
    monkeypatch.setenv("EMAIL_DAILY_LIMIT", "2")
    config.get_settings.cache_clear()
    sent = []
    monkeypatch.setattr(mail, "_deliver", lambda o, prof: sent.append(o.to_email))
    r = mail.send_due(s, [p])
    assert r["sent"] == 2 and len(sent) == 2 and "daily limit" in r["held"]
    assert s.query(Outreach).filter_by(status="draft").count() == 1
    assert s.query(Event).filter_by(kind="email").count() == 2
    # a day later the last one goes
    for o in s.query(Outreach).filter_by(status="sent"):
        o.sent_at = utcnow() - timedelta(hours=25)
    s.commit()
    assert mail.send_due(s, [p])["sent"] == 1


def test_never_sends_from_someone_elses_gmail(setup, monkeypatch):
    from jobagent import config

    s, p = setup
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
    monkeypatch.setenv("GMAIL_USER", "other@gmail.com")
    config.get_settings.cache_clear()
    assert "not Test Person's email" in mail.can_send(p)


def test_details_lists_missing_fields(profile_data):
    profile_data["apply"] = {"phone": "1", "linkedin": ""}
    rows, missing = details(profile_data)
    keys = dict(rows)
    assert keys["Full name"] == "Test Person" and keys["First name"] == "Test" and keys["Phone"] == "1"
    assert "LinkedIn" in missing and "Current CTC" in missing


def test_add_lead_saves_job_and_drafts_once(setup):
    s, p = setup
    desc = "Full Stack Engineer, Bengaluru. Node.js NestJS PostgreSQL React TypeScript Docker AWS, 2+ years."
    o, msg = mail.add_lead(s, p, "Leadco", "Full Stack Engineer", "https://leadco.in/jobs/1", "HR@Leadco.in",
                           "Bengaluru", desc)
    assert msg == "drafted" and o.to_email == "hr@leadco.in" and o.match.job.source == "web"
    assert "Full Stack Engineer" in o.subject and "https://leadco.in/jobs/1" in o.body
    o2, msg = mail.add_lead(s, p, "Leadco", "Full Stack Engineer", "https://leadco.in/jobs/1", "hr@leadco.in",
                            "Bengaluru", desc)
    assert o2 is None and "already" in msg
    assert mail.add_lead(s, p, "X", "Y", "https://x", "privacy@x.com")[0] is None


def test_missing_mailbox_is_skipped_without_sending(setup, monkeypatch):
    from jobagent import config

    s, p = setup
    mail.draft_new(s, p, min_score=0)
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
    config.get_settings.cache_clear()
    monkeypatch.setattr(mail, "mailbox_status", lambda a: ("missing", "550 5.1.1 does not exist"))
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", lambda *a, **k: pytest.fail("must not send"))
    r = mail.send_due(s, [p])
    assert r["skipped"] == 3 and r["sent"] == 0
    assert all(o.status == "skipped" and "does not exist" in o.error for o in s.query(Outreach))
    assert mail.sent_last_day(s) == 0  # no bounce, daily limit untouched


def test_mailbox_check_reads_server_answers(monkeypatch):
    class Fake:
        def __init__(self, answers): self.answers = list(answers)
        def __call__(self, *a, **k): return self
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self, *a): pass
        def mail(self, *a): pass
        def rcpt(self, addr): return self.answers.pop(0)

    monkeypatch.setattr(mail, "mail_hosts", lambda d: ["mx.example"])
    cases = [([(550, b"5.1.1 The email account that you tried to reach does not exist")], "missing"),
             ([(250, b"OK"), (550, b"5.1.1 no such user")], "ok"),
             ([(250, b"OK"), (250, b"OK")], "unknown"),  # accepts anything
             ([(550, b"5.7.1 blocked using Spamhaus")], "unknown")]  # blocks home IPs, says nothing
    for answers, want in cases:
        monkeypatch.setattr(mail.smtplib, "SMTP", Fake(answers))
        assert mail.mailbox_status("hr@x.com")[0] == want
    monkeypatch.setattr(mail, "mail_hosts", lambda d: [])
    assert mail.mailbox_status("hr@x.com")[0] == "missing"
