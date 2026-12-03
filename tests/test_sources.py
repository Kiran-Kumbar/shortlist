"""Parsers against trimmed copies of real API responses."""

from jobagent.sources import ashby, greenhouse, lever, smartrecruiters, workable
from jobagent.sources.base import Company, fingerprint, html_to_text, parse_dt

C = Company("Acme", "x", "acme")


def test_greenhouse_parse_double_escaped_html():
    data = {"jobs": [{"id": 42, "title": " Backend Engineer ", "absolute_url": "https://x/42",
                      "location": {"name": "Bengaluru, India"}, "departments": [{"name": "Eng"}],
                      "content": "&lt;p&gt;Build &amp;amp; ship APIs&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Node&lt;/li&gt;&lt;/ul&gt;",
                      "first_published": "2026-11-20T10:00:00-05:00"}]}
    [j] = greenhouse.parse(data, C)
    assert j.external_id == "42" and j.title == "Backend Engineer" and j.department == "Eng"
    assert "Build & ship APIs" in j.description and "<" not in j.description
    assert j.posted_at.isoformat() == "2026-11-20T15:00:00"


def test_lever_parse():
    data = [{"id": "abc", "text": "Full Stack Engineer", "hostedUrl": "https://h", "applyUrl": "https://h/apply",
             "categories": {"allLocations": ["Bangalore", "Remote"], "team": "Eng", "commitment": "Full-time"},
             "workplaceType": "hybrid", "descriptionPlain": "Intro", "lists": [{"text": "Must have", "content": "<li>React</li>"}],
             "additionalPlain": "Perks", "createdAt": 1764000000000}]
    [j] = lever.parse(data, C)
    assert j.location == "Bangalore / Remote" and j.apply_url.endswith("/apply")
    assert "Must have" in j.description and "React" in j.description and "Perks" in j.description
    assert j.posted_at is not None


def test_ashby_parse_skips_unlisted():
    data = {"jobs": [
        {"id": "1", "title": "AI Engineer", "jobUrl": "https://j/1", "location": "Bengaluru",
         "secondaryLocations": [{"location": "Remote - India"}], "isRemote": False, "isListed": True,
         "descriptionPlain": "LLM work", "compensation": {"compensationTierSummary": "₹30L"},
         "publishedAt": "2026-11-01T00:00:00Z"},
        {"id": "2", "title": "Hidden", "jobUrl": "https://j/2", "isListed": False},
    ]}
    [j] = ashby.parse(data, C)
    assert j.location == "Bengaluru / Remote - India" and j.salary == "₹30L"


def test_smartrecruiters_item_and_detail():
    item = {"id": "7", "name": "Software Engineer", "location": {"city": "Bengaluru", "country": "in", "remote": False},
            "releasedDate": "2026-11-10T00:00:00Z", "department": {"label": "Tech"},
            "typeOfEmployment": {"label": "Full-time"}}
    j = smartrecruiters.parse_item(item, C)
    assert j.external_id == "7" and "Bengaluru" in j.location
    smartrecruiters.apply_detail(j, {"postingUrl": "https://p", "applyUrl": "https://a",
                                     "jobAd": {"sections": {"jobDescription": {"text": "<p>Build</p>"},
                                                            "qualifications": {"text": "<p>3+ years</p>"}}}})
    assert "Build" in j.description and "3+ years" in j.description and j.apply_url == "https://a"


def test_workable_item_and_detail():
    item = {"shortcode": "ABC", "title": "Backend Developer", "remote": False,
            "location": {"city": "Pune", "country": "India", "countryCode": "IN"},
            "published": "2026-11-15T00:00:00Z", "department": ["Engineering"], "type": "full"}
    j = workable.parse_item(item, C)
    assert j.extra["country_code"] == "IN" and j.external_id == "ABC"
    workable.apply_detail(j, {"description": "<p>APIs</p>", "requirements": "<p>Node</p>", "benefits": "<p>Food</p>"})
    assert "APIs" in j.description and "Node" in j.description


def test_helpers():
    assert html_to_text("<p>a</p><p>b&nbsp;c</p>") == "a\n\nb c"
    assert parse_dt(None) is None and parse_dt("garbage") is None
    assert fingerprint("Acme", "SWE", "Bengaluru, India") == fingerprint("ACME", "swe", "bengaluru")
