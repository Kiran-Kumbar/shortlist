"""SmartRecruiters public postings API: https://developers.smartrecruiters.com/docs/posting-api

The list endpoint has no description, so details are fetched only for jobs `keep` accepts.
"""

import httpx

from .base import Company, Keep, RawJob, get_json, html_to_text, parse_dt

LIST = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
DETAIL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}"
PAGE = 100
MAX_PAGES = 20


def parse_item(j: dict, company: Company) -> RawJob:
    loc = j.get("location") or {}
    location = loc.get("fullLocation") or ", ".join(
        x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x)
    return RawJob(
        source="smartrecruiters",
        external_id=str(j["id"]),
        company=company.name,
        title=(j.get("name") or "").strip(),
        url=f"https://jobs.smartrecruiters.com/{company.slug}/{j['id']}",
        apply_url=f"https://jobs.smartrecruiters.com/{company.slug}/{j['id']}",
        location=location,
        remote=bool(loc.get("remote")),
        department=(j.get("department") or {}).get("label") or (j.get("function") or {}).get("label") or "",
        employment_type=(j.get("typeOfEmployment") or {}).get("label") or "",
        posted_at=parse_dt(j.get("releasedDate")),
        extra={"slug": company.slug, "level": (j.get("experienceLevel") or {}).get("label", "")},
    )


def apply_detail(job: RawJob, d: dict) -> RawJob:
    sections = (d.get("jobAd") or {}).get("sections") or {}
    parts = [html_to_text((sections.get(k) or {}).get("text"))
             for k in ("jobDescription", "qualifications", "additionalInformation")]
    job.description = "\n\n".join(p for p in parts if p)
    job.url = d.get("postingUrl") or job.url
    job.apply_url = d.get("applyUrl") or job.url
    return job


def fetch(client: httpx.Client, company: Company, keep: Keep | None = None,
          country: str = "in") -> list[RawJob]:
    out: list[RawJob] = []
    offset = 0
    for _ in range(MAX_PAGES):
        params = {"limit": PAGE, "offset": offset}
        if country:
            params["country"] = country
        data = get_json(client, LIST.format(slug=company.slug), params=params)
        items = data.get("content") or []
        for j in items:
            job = parse_item(j, company)
            if keep is None or keep(job):
                try:
                    apply_detail(job, get_json(client, DETAIL.format(slug=company.slug, id=job.external_id)))
                except httpx.HTTPError:
                    pass  # keep the job; scoring works on title alone if needed
                out.append(job)
        offset += PAGE
        if not items or offset >= data.get("totalFound", 0):
            break
    return out
