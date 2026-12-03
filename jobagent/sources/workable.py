"""Workable public careers API (the one apply.workable.com itself uses).

List: POST /api/v3/accounts/{slug}/jobs ; detail: GET /api/v2/accounts/{slug}/jobs/{shortcode}.
"""

import httpx

from .base import Company, Keep, RawJob, html_to_text, parse_dt

LIST = "https://apply.workable.com/api/v3/accounts/{slug}/jobs"
DETAIL = "https://apply.workable.com/api/v2/accounts/{slug}/jobs/{code}"
BODY = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
MAX_PAGES = 10


def parse_item(j: dict, company: Company) -> RawJob:
    loc = j.get("location") or {}
    location = ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x)
    code = j["shortcode"]
    url = f"https://apply.workable.com/{company.slug}/j/{code}/"
    return RawJob(
        source="workable",
        external_id=code,
        company=company.name,
        title=(j.get("title") or "").strip(),
        url=url,
        apply_url=url + "apply/",
        location=location,
        remote=bool(j.get("remote")) or j.get("workplace") == "remote",
        department=", ".join(j.get("department") or []),
        employment_type=j.get("type") or "",
        posted_at=parse_dt(j.get("published")),
        extra={"slug": company.slug, "country_code": loc.get("countryCode", "")},
    )


def apply_detail(job: RawJob, d: dict) -> RawJob:
    parts = [html_to_text(d.get(k)) for k in ("description", "requirements", "benefits")]
    job.description = "\n\n".join(p for p in parts if p)
    return job


def fetch(client: httpx.Client, company: Company, keep: Keep | None = None) -> list[RawJob]:
    out: list[RawJob] = []
    body = dict(BODY)
    for _ in range(MAX_PAGES):
        r = client.post(LIST.format(slug=company.slug), json=body)
        r.raise_for_status()
        data = r.json()
        for j in data.get("results") or []:
            job = parse_item(j, company)
            if keep is None or keep(job):
                try:
                    d = client.get(DETAIL.format(slug=company.slug, code=job.external_id))
                    d.raise_for_status()
                    apply_detail(job, d.json())
                except httpx.HTTPError:
                    pass
                out.append(job)
        token = data.get("nextPage")
        if not token:
            break
        body = {**BODY, "token": token}
    return out
