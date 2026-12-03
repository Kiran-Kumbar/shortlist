"""Store, dedupe, close, match per profile, LLM scoring with a fake model."""

from sqlalchemy import select

from jobagent import finder
from jobagent.models import Job, Match, Profile
from jobagent.scoring import candidate_brief, rule_score
from jobagent.sources import Company, RawJob

GOOD_DESC = ("We build with Node.js, NestJS, PostgreSQL, Redis, Docker and AWS. React and TypeScript on the "
             "frontend. LLM and RAG features. 2+ years of experience.")


def rj(i, title="Full Stack Engineer", company="Acme", location="Bengaluru, India", desc=GOOD_DESC, source="greenhouse"):
    return RawJob(source=source, external_id=str(i), company=company, title=title, url=f"https://x/{i}",
                  location=location, description=desc)


def add_profile(s, data, slug="p1"):
    p = Profile(slug=slug, name=data["name"], data=data)
    s.add(p)
    s.commit()
    return p


def result(jobs, company="Acme", ats="greenhouse"):
    return finder.FetchResult(Company(company, ats, "acme"), jobs)


def test_rule_score_good_vs_bad(profile_data):
    good = rule_score(rj(1), profile_data)
    assert good.passed and good.score >= 75 and "nestjs" in good.matched
    senior_ask = rule_score(rj(2, desc="Requires 8+ years of experience with Java"), profile_data)
    assert not senior_ask.passed and "8" in senior_ask.reasons[0]
    off_role = rule_score(rj(3, title="Sales Manager"), profile_data)
    assert not off_role.passed


def test_store_dedupes_and_closes(session, profile_data):
    keep = lambda j: True
    st = finder.store(session, [result([rj(1), rj(2, title="Backend Engineer")])], keep)
    assert st.new == 2
    # same job again from another board with the same company/title/city = duplicate
    st = finder.store(session, [result([rj(9, source="lever")], ats="lever")], keep)
    assert st.duplicates == 1
    # next run: job 2 disappeared from the board -> closed
    st = finder.store(session, [result([rj(1)])], keep)
    assert st.updated == 1 and st.closed == 1
    assert session.scalar(select(Job).where(Job.external_id == "2")).is_open is False


def test_errored_board_does_not_close_jobs(session):
    finder.store(session, [result([rj(1)])], lambda j: True)
    bad = finder.FetchResult(Company("Acme", "greenhouse", "acme"), error="timeout")
    assert finder.store(session, [bad], lambda j: True).closed == 0


def test_matches_are_per_profile(session, profile_data):
    finder.store(session, [result([rj(1), rj(2, title="Backend Engineer"), rj(3, title="Senior Engineer")])],
                 lambda j: True)
    a = add_profile(session, profile_data, "a")
    other = dict(profile_data, name="B", preferences={**profile_data["preferences"], "titles_include": ["backend"]})
    b = add_profile(session, other, "b")
    assert finder.match_profile(session, a) == 2      # full stack + backend; senior filtered
    assert finder.match_profile(session, b) == 1      # backend only
    assert finder.match_profile(session, a) == 0      # idempotent
    assert {m.profile_id for m in session.scalars(select(Match))} == {a.id, b.id}


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.calls = reply, 0

    def json_chat(self, system, user, **kw):
        self.calls += 1
        assert "CANDIDATE" in user and "JOB" in user
        return self.reply


def test_llm_scoring_updates_and_auto_rejects(session, profile_data):
    finder.store(session, [result([rj(1), rj(2, title="Backend Engineer")])], lambda j: True)
    p = add_profile(session, profile_data)
    finder.match_profile(session, p)
    fake = FakeLLM({"score": 30, "verdict": "skip", "reasons": ["US only"], "missing": [],
                    "red_flags": ["US work authorization only"]})
    scored, errors = finder.score_profile(session, p, fake, limit=1)
    assert (scored, errors, fake.calls) == (1, 0, 1)
    m = session.scalar(select(Match).where(Match.llm_score.is_not(None)))
    assert m.score == 30 and m.status == "rejected" and "US work" in m.notes
    # good verdict keeps it in the queue
    finder.score_profile(session, p, FakeLLM({"score": 88, "verdict": "apply", "reasons": ["fit"],
                                              "missing": [], "red_flags": []}), limit=5)
    assert session.scalar(select(Match).where(Match.llm_score == 88)).status == "new"


def test_candidate_brief_has_facts(profile_data):
    b = candidate_brief(profile_data)
    assert "Full-Stack Engineer" in b and "NestJS" in b and "Shop" in b


def test_profiles_sync(tmp_path, session):
    import yaml

    from jobagent.profiles import active_profiles, sync_profiles
    from tests.conftest import PROFILE

    for slug in ("asha", "_template"):
        (tmp_path / slug).mkdir()
        (tmp_path / slug / "profile.yaml").write_text(yaml.safe_dump(PROFILE))
    off = dict(PROFILE, active=False)
    (tmp_path / "off").mkdir()
    (tmp_path / "off" / "profile.yaml").write_text(yaml.safe_dump(off))
    sync_profiles(session, tmp_path)
    assert [p.slug for p in active_profiles(session)] == ["asha"]
    sync_profiles(session, tmp_path)  # re-sync updates, no duplicates
    assert session.query(Profile).count() == 2


def test_companies_file_loads():
    from jobagent.config import get_settings

    cs = finder.load_companies(get_settings().companies_file)
    assert len(cs) >= 40 and {c.ats for c in cs} <= {"greenhouse", "lever", "ashby", "smartrecruiters", "workable"}
