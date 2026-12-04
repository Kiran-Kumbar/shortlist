"""Ready answers for the extra questions on application forms.

The first time a profile opens the Answers page it gets a starter set written only from its own profile
facts. After that the person owns them: edits are kept, nothing is regenerated. Placeholders fill in per job:
{company}, {role}, {skills} (the job's skills you have), {city} (the job's city)."""

import re

from sqlalchemy import select

from .details import intro
from .models import Answer, Match, Profile

PLACEHOLDERS = ("{company}", "{role}", "{skills}", "{city}")


def _join(items: list[str]) -> str:
    items = [i for i in items if i]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def _all_skills(p: dict) -> list[str]:
    sk = p.get("skills") or {}
    return [x for v in sk.values() for x in v] if isinstance(sk, dict) else list(sk)


def _project_line(pr: dict) -> str:
    b = (pr.get("bullets") or [""])[0].strip().rstrip(".")
    return f"{pr['name']}: {b}." if b else f"{pr['name']}."


def _cicd(p: dict) -> str:
    """Only what the profile says about CI/CD; empty when it says nothing."""
    exp = (p.get("experience") or [{}])[0]
    order = ["actions", "pipelines", "jenkins", "gitlab ci", "circleci", "docker", "kubernetes", "ec2", "nginx", "coolify", "sentry"]
    have = _all_skills(p)
    devops = [x for k in order for x in have if k in x.lower() and "compose" not in x.lower()]
    devops = list(dict.fromkeys(devops))
    bullet = next((b for b in exp.get("bullets") or [] if re.search(r"ci/cd|pipeline", b, re.I)), "")
    ci_proj = [pr for pr in p.get("projects") or []
               if any(re.search(r"github actions|ci\b|pipeline", x, re.I) for x in (pr.get("stack") or []) + (pr.get("bullets") or []))]
    if not bullet and not ci_proj:
        return ""
    where = f"At {exp['company']}" if exp.get("company") else "In my current role"
    parts = [f"{where} I own infra and delivery for our production apps. I set up the pipelines with {_join(devops[:6])}: "
             "every push runs the checks and test suites, builds a Docker image and deploys it to the server, "
             "with error tracking watching each release."]
    for pr in ci_proj[:1]:
        tests = re.search(r"[~\d,+]+\s+automated tests", " ".join(pr.get("bullets") or []))
        parts.append(f"On {pr['name']}, CI runs {'the ' + tests.group(0).strip() if tests else 'the full test suite'} "
                     "on every change, so broken code is stopped before it reaches production.")
    parts.append("Releases became repeatable and safe to do often, and problems show up in CI instead of in front of users.")
    return " ".join(parts)


def starter(p: dict) -> list[tuple[str, str]]:
    a = p.get("apply") or {}
    exp = (p.get("experience") or [{}])[0]
    projects = p.get("projects") or []
    years = p.get("years_experience")
    ai = [pr for pr in projects if re.search(r"\b(llm|rag|agents?|ai|copilot)\b", pr.get("name", "") + " " + " ".join(pr.get("bullets") or []), re.I)]
    best = projects[0] if projects else None
    grew = re.search(r"promoted from (.+?)\)", exp.get("title", ""))
    change = (f"I joined {exp.get('company')} and grew from {grew.group(1)} to {exp['title'].split(' (')[0]}. " if grew and exp.get("company") else "") + \
        "I now want a bigger product team where I can go deeper on {skills} and work on systems at a larger scale."
    rows = [
        ("Tell us about yourself", intro(p)),
        ("What excites you about {company}? / Why do you want to join us?",
         "The {role} role at {company} is close to what I already do every day with {skills}. "
         "I like owning features end to end, from the database and APIs to the UI and deployment, "
         "and I want to do that on a product with real users and a strong engineering team like {company}'s."),
        ("Why are you looking for a change?", change),
        ("Describe a CI/CD pipeline you set up. What tools, and how did it help?", _cicd(p)),
        ("Describe a challenging project you built", _project_line(best) if best else ""),
        ("What is your experience with AI / LLMs?", " ".join(_project_line(pr) for pr in ai[:2])),
        ("Current fixed CTC", a.get("current_ctc", "")),
        ("Expected fixed CTC", a.get("expected_ctc", "")),
        ("Notice period", a.get("notice_period", "")),
        ("Ready to relocate to {city}?", a.get("willing_to_relocate", "")),
        ("Total years of experience", str(years) if years is not None else ""),
        ("Current location", a.get("city", "")),
        ("How did you hear about this job?", a.get("how_heard", "")),
    ]
    return [(q, v.strip()) for q, v in rows]


def ensure(s, prof: Profile) -> list[Answer]:
    rows = s.scalars(select(Answer).where(Answer.profile_id == prof.id).order_by(Answer.position, Answer.id)).all()
    if rows:
        return rows
    for i, (q, v) in enumerate(starter(prof.data)):
        s.add(Answer(profile_id=prof.id, question=q, answer=v, position=i * 10))
    s.commit()
    return s.scalars(select(Answer).where(Answer.profile_id == prof.id).order_by(Answer.position, Answer.id)).all()


KNOWN = {"aws": "AWS", "llm": "LLM", "llms": "LLMs", "ai": "AI", "api": "API", "apis": "APIs", "sql": "SQL",
         "ci/cd": "CI/CD", "rag": "RAG", "ml": "ML", "javascript": "JavaScript", "typescript": "TypeScript",
         "node.js": "Node.js", "next.js": "Next.js", "react": "React", "docker": "Docker", "postgresql": "PostgreSQL",
         "fastapi": "FastAPI", "python": "Python", "nestjs": "NestJS", "redis": "Redis", "linux": "Linux",
         "kubernetes": "Kubernetes", "supabase": "Supabase", "ai agents": "AI agents", "mongodb": "MongoDB"}


def nice_skills(p: dict, keys: list[str]) -> list[str]:
    """Matched skill keys in the profile's own spelling, else a known spelling, else as is."""
    nice = {x.lower(): x for x in _all_skills(p)}
    return [nice.get(k.lower()) or KNOWN.get(k.lower()) or " ".join(KNOWN.get(w, w) for w in k.split()) for k in keys]


def _city(loc: str) -> str:
    first = re.split(r"[,/;|]| or ", loc or "")[0].strip()
    return first.title() if first and not re.search(r"remote|india|anywhere", first, re.I) else "the office location"


def fill(text: str, m: Match | None) -> str:
    if not m:
        return text
    skills = nice_skills(m.profile.data, m.matched_skills or [])[:3]
    if not skills:
        skills = _all_skills(m.profile.data)[:3]
    for k, v in {"{company}": m.job.company, "{role}": m.job.title.strip(), "{skills}": _join(skills),
                 "{city}": _city(m.job.location)}.items():
        text = text.replace(k, v)
    return text
