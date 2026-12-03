from datetime import datetime, timedelta

import pytest

from jobagent import filters
from jobagent.sources.base import RawJob


def job(title="Software Engineer", location="Bengaluru, India", remote=False, **kw):
    return RawJob(source="t", external_id="1", company="Acme", title=title, url="u",
                  location=location, remote=remote, **kw)


@pytest.mark.parametrize("loc,remote,ok", [
    ("Bengaluru, Karnataka, India", False, True),
    ("bangalore", False, True),
    ("Hyderabad", False, True),
    ("Remote - India", True, True),
    ("Remote, Global", True, True),
    ("Remote", True, True),
    ("San Francisco, CA", False, False),
    ("Remote - US", True, False),
    ("London, UK", False, False),
])
def test_location(loc, remote, ok):
    assert filters.location_ok(job(location=loc, remote=remote), {}) is ok


def test_workable_country_code_counts_as_india():
    assert filters.location_ok(job(location="Somewhere", extra={"country_code": "IN"}), {})


def test_global_remote_can_be_turned_off():
    assert not filters.location_ok(job(location="Remote", remote=True), {"accept_global_remote": False})


@pytest.mark.parametrize("title,ok", [
    ("Software Engineer", True),
    ("Software Engineer II", True),
    ("SDE 2", True),
    ("Senior Software Engineer", False),
    ("Sr. Backend Engineer", False),
    ("Staff Engineer", False),
    ("Software Engineer 3", False),
    ("Software Engineer III", False),
    ("Engineering Manager", False),
    ("Account Executive", False),
    ("Software Engineering Intern", False),
    ("Technical Support Engineer 2", False),
    ("Developer Relations Engineer", False),
])
def test_title_defaults(title, ok):
    assert filters.title_ok(title, {})[0] is ok


def test_title_include_and_extra_excludes():
    prefs = {"titles_include": ["backend", "full stack"], "titles_exclude": ["android"]}
    assert filters.title_ok("Backend Engineer", prefs)[0]
    assert not filters.title_ok("Data Scientist", prefs)[0]
    assert not filters.title_ok("Android Backend Engineer", prefs)[0]
    assert filters.title_ok("Account Executive", {"use_default_excludes": False})[0]


def test_exclude_senior_off_allows_senior_titles():
    assert filters.title_ok("Senior Software Engineer", {"exclude_senior": False})[0]


@pytest.mark.parametrize("text,years", [
    ("We need 2-4 years of experience in Node", 2),
    ("3+ years of experience building APIs", 3),
    ("Minimum 5 years in backend", 5),
    ("at least 4 yrs", 4),
    ("5+ years' professional software engineering experience", 5),
    ("Great culture, fast growth", None),
    ("founded 25 years ago", None),
])
def test_min_years(text, years):
    assert filters.min_years(text) == years


def test_fresh():
    now = datetime(2026, 12, 1)
    assert filters.fresh_ok(None, 30, now)
    assert filters.fresh_ok(now - timedelta(days=10), 30, now)
    assert not filters.fresh_ok(now - timedelta(days=40), 30, now)


def test_scam_flags_ignore_warnings():
    assert filters.scam_flags("Pay a registration fee of Rs 500 to join.") == ["registration fee"]
    assert filters.scam_flags("We will never ask candidates to make a payment to apply.") == []
    assert filters.scam_flags("Payment to applications team is handled monthly.") == []
