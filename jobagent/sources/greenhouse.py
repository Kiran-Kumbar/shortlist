"""Greenhouse public job board API: https://developers.greenhouse.io/job-board.html"""

import httpx

from .base import Company, Keep, RawJob, get_json, html_to_text, parse_dt

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"


def parse(data: dict, company: Company) -> list[RawJob]:
    jobs = []
    for j in data.get("jobs", []):
        location = (j.get("location") or {}).get("name", "") or ""
        depts = ", ".join(d.get("name", "") for d in j.get("departments") or [] if d.get("name"))
        jobs.append(RawJob(
            source="greenhouse",
            external_id=str(j["id"]),
            company=company.name,
            title=(j.get("title") or "").strip(),
            url=j.get("absolute_url", ""),
            apply_url=j.get("absolute_url", ""),
            location=location,
            remote="remote" in location.lower(),
            department=depts,
            description=html_to_text(j.get("content")),
            posted_at=parse_dt(j.get("first_published") or j.get("updated_at")),
            extra={"slug": company.slug},
        ))
    return jobs


def fetch(client: httpx.Client, company: Company, keep: Keep | None = None) -> list[RawJob]:
    return parse(get_json(client, API.format(slug=company.slug)), company)
