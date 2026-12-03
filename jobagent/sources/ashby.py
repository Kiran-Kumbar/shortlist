"""Ashby public job board API: https://developers.ashbyhq.com/docs/public-job-posting-api"""

import httpx

from .base import Company, Keep, RawJob, get_json, html_to_text, parse_dt

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


def parse(data: dict, company: Company) -> list[RawJob]:
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""]
        locs += [s.get("location", "") for s in j.get("secondaryLocations") or []]
        location = " / ".join(l for l in locs if l)
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        jobs.append(RawJob(
            source="ashby",
            external_id=j["id"],
            company=company.name,
            title=(j.get("title") or "").strip(),
            url=j.get("jobUrl", ""),
            apply_url=j.get("applyUrl") or j.get("jobUrl", ""),
            location=location,
            remote=bool(j.get("isRemote")) or (j.get("workplaceType") or "").lower() == "remote",
            department=j.get("department") or j.get("team") or "",
            employment_type=j.get("employmentType") or "",
            salary=comp,
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
            posted_at=parse_dt(j.get("publishedAt")),
            extra={"slug": company.slug},
        ))
    return jobs


def fetch(client: httpx.Client, company: Company, keep: Keep | None = None) -> list[RawJob]:
    return parse(get_json(client, API.format(slug=company.slug)), company)
