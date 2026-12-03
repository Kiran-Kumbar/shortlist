"""Lever public postings API: https://github.com/lever/postings-api"""

import httpx

from .base import Company, Keep, RawJob, get_json, html_to_text, parse_dt

API = "https://api.lever.co/v0/postings/{slug}?mode=json"


def _description(j: dict) -> str:
    parts = [j.get("descriptionPlain") or ""]
    for block in j.get("lists") or []:
        items = block.get("content") or ""
        parts.append(f"{block.get('text', '')}\n{html_to_text(items)}")
    parts.append(j.get("additionalPlain") or "")
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def parse(data: list, company: Company) -> list[RawJob]:
    jobs = []
    for j in data or []:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or ([cat["location"]] if cat.get("location") else [])
        location = " / ".join(locs)
        workplace = (j.get("workplaceType") or "").lower()
        jobs.append(RawJob(
            source="lever",
            external_id=j["id"],
            company=company.name,
            title=(j.get("text") or "").strip(),
            url=j.get("hostedUrl", ""),
            apply_url=j.get("applyUrl") or j.get("hostedUrl", ""),
            location=location,
            remote=workplace == "remote" or "remote" in location.lower(),
            department=cat.get("team") or cat.get("department") or "",
            employment_type=cat.get("commitment") or "",
            description=_description(j),
            posted_at=parse_dt(j.get("createdAt")),
            extra={"slug": company.slug, "workplace": workplace},
        ))
    return jobs


def fetch(client: httpx.Client, company: Company, keep: Keep | None = None) -> list[RawJob]:
    return parse(get_json(client, API.format(slug=company.slug)), company)
