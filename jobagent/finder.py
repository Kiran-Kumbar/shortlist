"""The pipeline: fetch -> store -> match per profile -> LLM score the best ones."""

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import filters
from .llm import LLM, LLMError
from .models import Event, Job, Match, Profile, utcnow
from .scoring import llm_score, rule_score
from .sources import SOURCES, Company, RawJob
from .sources.base import make_client

log = logging.getLogger("jobagent")


def load_companies(path: Path) -> list[Company]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for c in data.get("companies", []):
        if c.get("ats") not in SOURCES:
            raise ValueError(f"unknown ats '{c.get('ats')}' for {c.get('name')}")
        out.append(Company(name=c["name"], ats=c["ats"], slug=str(c["slug"])))
    return out


@dataclass
class FetchResult:
    company: Company
    jobs: list[RawJob] = field(default_factory=list)
    error: str = ""


def fetch_all(companies: list[Company], keep, workers: int = 8, timeout: float = 25.0) -> list[FetchResult]:
    results = []
    with make_client(timeout) as client, ThreadPoolExecutor(workers) as pool:
        futs = {pool.submit(SOURCES[c.ats], client, c, keep): c for c in companies}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                results.append(FetchResult(c, fut.result()))
            except Exception as e:  # one broken board must not stop the run
                results.append(FetchResult(c, error=f"{type(e).__name__}: {str(e)[:200]}"))
    return results


@dataclass
class StoreStats:
    new: int = 0
    updated: int = 0
    duplicates: int = 0
    closed: int = 0


def store(s: Session, results: list[FetchResult], keep) -> StoreStats:
    st = StoreStats()
    now = utcnow()
    for r in results:
        if r.error:
            continue  # don't close jobs of a board we couldn't read
        seen = {rj.external_id for rj in r.jobs}  # everything still listed on the board
        for rj in r.jobs:
            if not keep(rj):
                continue
            job = s.scalar(select(Job).where(Job.source == rj.source, Job.external_id == rj.external_id))
            if job:
                job.last_seen, job.is_open = now, True
                if rj.description:
                    job.description = rj.description
                job.title, job.location = rj.title, rj.location
                st.updated += 1
                continue
            dup = s.scalar(select(Job).where(Job.fingerprint == rj.fingerprint, Job.is_open.is_(True)))
            if dup:
                dup.last_seen = now
                st.duplicates += 1
                continue
            s.add(Job(source=rj.source, external_id=rj.external_id, fingerprint=rj.fingerprint,
                      company=rj.company, title=rj.title[:300], location=rj.location[:300], remote=rj.remote,
                      department=rj.department[:200], employment_type=rj.employment_type[:100],
                      salary=rj.salary[:200], url=rj.url, apply_url=rj.apply_url, description=rj.description,
                      posted_at=rj.posted_at, first_seen=now, last_seen=now))
            s.flush()  # so a later same-fingerprint job in this run is seen as a duplicate
            st.new += 1
        # anything of this board we had open but didn't see now is gone
        source = r.company.ats
        for job in s.scalars(select(Job).where(Job.source == source, Job.company == r.company.name,
                                               Job.is_open.is_(True))):
            if job.external_id not in seen and job.last_seen < now:
                job.is_open = False
                st.closed += 1
                for m in job.matches:
                    if m.status == "new":
                        m.status = "closed"
    s.commit()
    return st


def match_profile(s: Session, profile: Profile) -> int:
    """Create Match rows for open jobs this profile hasn't seen yet. Returns how many were added."""
    data = profile.data
    prefs = data.get("preferences", {})
    min_rule = prefs.get("min_rule_score", 45)
    max_age = prefs.get("max_job_age_days", 30)
    have = set(s.scalars(select(Match.job_id).where(Match.profile_id == profile.id)))
    added = 0
    for job in s.scalars(select(Job).where(Job.is_open.is_(True))):
        if job.id in have:
            continue
        if not filters.fresh_ok(job.posted_at, max_age):
            continue
        rr = rule_score(job, data)
        if not rr.passed or rr.score < min_rule:
            continue
        s.add(Match(profile_id=profile.id, job_id=job.id, rule_score=rr.score, reasons=rr.reasons,
                    matched_skills=rr.matched, missing_skills=rr.missing, min_years=rr.min_years))
        added += 1
    s.commit()
    return added


def score_profile(s: Session, profile: Profile, llm: LLM, limit: int) -> tuple[int, int]:
    """LLM-score the best unscored matches. Returns (scored, errors)."""
    q = (select(Match).where(Match.profile_id == profile.id, Match.status == "new",
                             Match.llm_score.is_(None))
         .order_by(Match.rule_score.desc()).limit(limit))
    scored = errors = 0
    for m in s.scalars(q).all():
        try:
            out = llm_score(llm, m.job, profile.data)
        except LLMError as e:
            errors += 1
            log.warning("llm failed for match %s: %s", m.id, e)
            if "rate limited" in str(e):
                break
            continue
        m.llm_score, m.verdict = out["score"], out["verdict"]
        m.reasons = out["reasons"] or m.reasons
        m.red_flags = out["red_flags"]
        if out["missing"]:
            m.missing_skills = out["missing"]
        if out["red_flags"] and out["verdict"] == "skip":
            m.status = "rejected"
            m.notes = "auto: " + "; ".join(out["red_flags"])[:400]
        scored += 1
        s.commit()
    return scored, errors


def keep_for(profiles: list[Profile]):
    prefs = [p.data.get("preferences", {}) for p in profiles]
    return lambda rj: any(filters.prefilter(rj, pr) for pr in prefs)


def run_find(s: Session, companies: list[Company], profiles: list[Profile], timeout: float = 25.0) -> dict:
    if not profiles:
        raise RuntimeError("no active profiles - add one under profiles/ and run `jobagent profiles`")
    keep = keep_for(profiles)
    results = fetch_all(companies, keep, timeout=timeout)
    errors = [f"{r.company.name}: {r.error}" for r in results if r.error]
    fetched = sum(len(r.jobs) for r in results)
    st = store(s, results, keep)
    per_profile = {p.slug: match_profile(s, p) for p in profiles}
    summary = {"boards": len(companies), "board_errors": errors, "fetched": fetched,
               "new_jobs": st.new, "updated": st.updated, "duplicates": st.duplicates,
               "closed": st.closed, "new_matches": per_profile}
    msg = (f"{len(companies)} boards, {fetched} relevant jobs, {st.new} new, {st.closed} closed, "
           f"matches {per_profile}" + (f", {len(errors)} board errors" if errors else ""))
    s.add(Event(kind="find", message=msg))
    for e in errors:
        s.add(Event(kind="error", message=e))
    s.commit()
    return summary


def run_score(s: Session, profiles: list[Profile], llm: LLM | None, limit: int) -> dict:
    if llm is None:
        return {"skipped": "no GROQ_API_KEY set; rule scores only"}
    out = {}
    for p in profiles:
        scored, errors = score_profile(s, p, llm, limit)
        out[p.slug] = {"scored": scored, "errors": errors}
        s.add(Event(profile_id=p.id, kind="score", message=f"LLM scored {scored} ({errors} errors)"))
    s.commit()
    return out
