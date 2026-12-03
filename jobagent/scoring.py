"""Two-stage scoring.

1. Rule score (free, instant): skill overlap, title fit, experience fit, location.
2. LLM score (optional): only the best rule-scored jobs go to the model, which reads the
   full post against the person's real facts and returns score, verdict, reasons and gaps.
"""

import re
from dataclasses import dataclass, field

from . import filters
from .llm import LLM, LLMError
from .skills import find_skills, normalize


@dataclass
class RuleResult:
    score: int
    passed: bool
    reasons: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    min_years: int | None = None
    red_flags: list[str] = field(default_factory=list)


def profile_skills(profile: dict) -> set[str]:
    sk = profile.get("skills", {})
    items = sk if isinstance(sk, list) else [s for v in sk.values() for s in v]
    for p in profile.get("projects", []):
        items = [*items, *p.get("stack", [])]
    return normalize(items)


def rule_score(job, profile: dict) -> RuleResult:
    """`job` is a RawJob or a Job row (same attribute names)."""
    prefs = profile.get("preferences", {})
    years = float(profile.get("years_experience", 0))

    ok, why = filters.title_ok(job.title, prefs)
    if not ok:
        return RuleResult(0, False, [why])
    if not filters.location_ok(job, prefs):
        return RuleResult(0, False, ["location not wanted"])

    text = f"{job.title}\n{job.description}"
    flags = filters.scam_flags(text)
    if flags:
        return RuleResult(0, False, ["possible scam: " + ", ".join(flags)], red_flags=flags)

    req_years = filters.min_years(job.description)
    max_gap = prefs.get("max_years_gap", 2)
    if req_years is not None and req_years > years + max_gap:
        return RuleResult(0, False, [f"asks {req_years}+ yrs, you have {years:g}"], min_years=req_years)

    have = profile_skills(profile)
    wanted = find_skills(text)
    matched = sorted(wanted & have)
    missing = sorted(wanted - have)
    coverage = len(matched) / len(wanted) if wanted else 0.3
    # a post that names many of your skills is a good sign even if it lists extras
    depth = min(len(matched) / 6, 1.0)
    skill_part = 0.4 * coverage + 0.6 * depth

    strong = prefs.get("titles_strong", [])
    title_part = 1.0 if any(re.search(re.escape(s), job.title, re.I) for s in strong) else 0.7

    if req_years is None:
        exp_part = 0.75
    elif req_years <= years:
        exp_part = 1.0
    elif req_years <= years + 1:
        exp_part = 0.6
    else:
        exp_part = 0.3

    loc = (job.location or "").lower()
    cities = [c.lower() for c in prefs.get("preferred_cities", [])]
    if any(c in loc for c in cities):
        loc_part = 1.0
    elif filters.INDIA.search(loc):
        loc_part = 0.8
    else:
        loc_part = 0.85  # remote

    score = round(100 * (0.5 * skill_part + 0.2 * title_part + 0.2 * exp_part + 0.1 * loc_part))
    reasons = [f"skills {len(matched)}/{len(wanted) or '?'} matched"]
    reasons.append(f"asks {req_years}+ yrs" if req_years is not None else "experience not stated")
    return RuleResult(score, True, reasons, matched, missing, req_years)


# ---------------------------------------------------------------- LLM stage

SYSTEM = (
    "You are a strict technical recruiter screening a job post for one specific candidate. "
    "Judge only from the candidate facts given; never assume skills they did not list. "
    "Reply with JSON only."
)

PROMPT = """CANDIDATE
{candidate}

JOB
Company: {company}
Title: {title}
Location: {location}
Description:
{description}

Return JSON with exactly these keys:
- "score": 0-100, how likely this candidate gets shortlisted (role fit, must-have skills, years, location).
- "verdict": "apply", "maybe" or "skip".
- "reasons": up to 3 short strings, strongest first.
- "missing": must-have skills or requirements the candidate lacks (short strings).
- "red_flags": anything that blocks applying, e.g. "US work authorization only", "needs 6+ years", "onsite outside India". Empty list if none.
"""


def candidate_brief(profile: dict) -> str:
    lines = [
        f"{profile.get('headline', '')}. {profile.get('years_experience', '?')} years experience. "
        f"Based in {profile.get('location', '')}; open to: {', '.join(profile.get('preferences', {}).get('preferred_cities', []))}, remote.",
    ]
    sk = profile.get("skills", {})
    if isinstance(sk, dict):
        for k, v in sk.items():
            lines.append(f"{k}: {', '.join(v)}")
    for exp in profile.get("experience", []):
        lines.append(f"Experience: {exp.get('title')} at {exp.get('company')} ({exp.get('dates')})")
    for p in profile.get("projects", [])[:8]:
        first = (p.get("bullets") or [""])[0]
        lines.append(f"Project: {p['name']} [{', '.join(p.get('stack', []))}] - {first[:220]}")
    return "\n".join(lines)


def llm_score(llm: LLM, job, profile: dict) -> dict:
    desc = re.sub(r"\n{3,}", "\n\n", job.description or "")[:6000]
    out = llm.json_chat(SYSTEM, PROMPT.format(
        candidate=candidate_brief(profile), company=job.company, title=job.title,
        location=job.location or "not stated", description=desc or "(no description)"))
    try:
        score = max(0, min(100, int(out.get("score", 0))))
    except (TypeError, ValueError) as e:
        raise LLMError(f"bad score: {out}") from e
    verdict = str(out.get("verdict", "")).lower()
    if verdict not in ("apply", "maybe", "skip"):
        verdict = "apply" if score >= 70 else "maybe" if score >= 50 else "skip"
    as_list = lambda v: [str(x)[:200] for x in v][:6] if isinstance(v, list) else []
    return {"score": score, "verdict": verdict, "reasons": as_list(out.get("reasons")),
            "missing": as_list(out.get("missing")), "red_flags": as_list(out.get("red_flags"))}
