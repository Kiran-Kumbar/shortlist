"""Auto-apply on real (local) pages: submits only complete forms, saves the rest as 'needs you'."""

from types import SimpleNamespace

import pytest

from jobagent import apply as ap

PROFILE = {"name": "Asha Rao", "email": "a@example.com", "years_experience": 2, "preferences": {},
           "apply": {"phone": "+91 90000 00000", "city": "Pune"}}

FORM = """<form onsubmit="event.preventDefault(); document.body.innerHTML = '<h1>Thank you for applying</h1>'">
<label for=fn>First Name *</label><input id=fn required>
<label for=ln>Last Name *</label><input id=ln required>
<label for=em>Email *</label><input id=em type=email required>
{extra}
<button type=submit>Submit application</button></form>"""


class FakeSession:
    def add(self, x):
        pass

    def commit(self):
        pass


@pytest.fixture(scope="module")
def browser():
    sp = pytest.importorskip("playwright.sync_api")
    with sp.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(headless=True)
        except Exception:
            try:
                b = pw.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                pytest.skip(f"no browser: {e}")
        yield b
        b.close()


def run(browser, tmp_path, monkeypatch, extra="", saved=None):
    monkeypatch.setattr(ap, "PROOF_DIR", tmp_path)
    page = browser.new_page()
    page.set_content(FORM.format(extra=extra))
    m = SimpleNamespace(id=7, status="applying", notes="", profile_id=1, applied_at=None, proof_path=None,
                        job=SimpleNamespace(company="Acme", title="Dev"))
    filler = ap.FormFiller(page, ap.build_answers(PROFILE), "", True, "Acme – Dev", saved)
    return ap._auto_apply(FakeSession(), m, page, filler, poll=0.1), m


def test_complete_form_is_submitted(browser, tmp_path, monkeypatch):
    r, m = run(browser, tmp_path, monkeypatch)
    assert r == "applied" and m.status == "applied"
    assert (tmp_path / "7.png").exists() and (tmp_path / "7-form.png").exists()


def test_missing_required_field_is_left_for_you(browser, tmp_path, monkeypatch):
    r, m = run(browser, tmp_path, monkeypatch, '<label for=q>Why do you want to join us? *</label><textarea id=q required></textarea>')
    assert r == "needs_you" and m.status == "needs_you" and "Why do you want" in m.notes


def test_consent_box_is_never_ticked(browser, tmp_path, monkeypatch):
    r, m = run(browser, tmp_path, monkeypatch, '<label><input type=checkbox required> I agree to the privacy policy</label>')
    assert r == "needs_you"


def test_saved_answer_fills_free_text_question(browser, tmp_path, monkeypatch):
    saved = [("Why do you want to join {company}?", "Because Acme builds dev tools."), ("Expected CTC?", "")]
    r, m = run(browser, tmp_path, monkeypatch,
               '<label for=q>Why do you want to join us? *</label><textarea id=q required></textarea>', saved)
    assert r == "applied"


def test_saved_answer_matching():
    saved = [("Why do you want to join {company}?", "A"), ("What is your notice period?", "B"), ("Expected CTC", "")]
    assert ap.saved_answer("Why do you want to join Acme?", saved) == "A"
    assert ap.saved_answer("Notice period", saved) == "B"
    assert ap.saved_answer("Expected CTC (LPA)", saved) is None  # empty answers stay with you
    assert ap.saved_answer("I agree to the terms", saved) is None


def test_auto_picks_skip_low_scores_red_flags_and_roles_already_applied(session):
    from jobagent.cli import auto_picks
    from jobagent.models import Job, Match, Profile

    p = Profile(slug="p", name="P", data={})
    session.add(p)
    rows = [("Acme", "Dev", "applied", 90, []), ("Acme", "Dev", "approved", 90, []),  # same role posted twice
            ("Beta", "Dev", "new", 80, []), ("Gamma", "Dev", "new", 60, []), ("Delta", "Dev", "new", 95, ["US only"]),
            ("Eps", "Dev", "approved", 75, [])]
    for i, (co, title, st, sc, flags) in enumerate(rows):
        j = Job(source="greenhouse", external_id=str(i), fingerprint=str(i), company=co, title=title, url=f"u{i}")
        session.add(Match(profile=p, job=j, status=st, rule_score=sc, red_flags=flags))
    session.commit()
    got = [m.job.company for m in auto_picks(session, [p], 10, 70, {"greenhouse"})]
    assert got == ["Eps", "Beta"]  # saved ones first, then by score
