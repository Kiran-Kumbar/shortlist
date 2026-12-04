"""Copy-ready answers for filling application forms by hand. Everything comes from profile.yaml;
nothing is made up, and fields the profile leaves empty are listed as missing."""


def _skills(p: dict, n: int = 15) -> list[str]:
    out = []
    for vals in (p.get("skills") or {}).values():
        for v in vals or []:
            if v not in out:
                out.append(v)
    return out[:n]


def intro(p: dict) -> str:
    """Two-line 'about me' built only from the profile's own words."""
    exp = (p.get("experience") or [{}])[0]
    head = p.get("headline", "").strip()
    years = p.get("years_experience")
    first = f"{head} with {years} years of experience" if head and years is not None else head
    if exp.get("company"):
        first += f" at {exp['company'].rstrip('.')}"
    bullets = [b.strip().rstrip(".") for b in (exp.get("bullets") or [])[:2]]
    return ". ".join([first, *bullets]).strip(". ") + "."


def details(p: dict) -> tuple[list[tuple[str, str]], list[str]]:
    """(rows to show with a copy button, labels the profile has no answer for)."""
    a = p.get("apply") or {}
    name = (p.get("name") or "").split()
    exp = (p.get("experience") or [{}])[0]
    edu = (p.get("education") or [{}])[0]
    years = p.get("years_experience")
    rows = [
        ("Full name", p.get("name")),
        ("First name", name[0] if name else ""),
        ("Last name", " ".join(name[1:])),
        ("Email", p.get("email")),
        ("Phone", a.get("phone")),
        ("City", a.get("city")),
        ("Location", p.get("location")),
        ("Total experience", f"{years} years" if years is not None else ""),
        ("Current company", a.get("current_company") or exp.get("company")),
        ("Current title", a.get("current_title")),
        ("Notice period", a.get("notice_period")),
        ("Current CTC", a.get("current_ctc")),
        ("Expected CTC", a.get("expected_ctc")),
        ("Willing to relocate", a.get("willing_to_relocate")),
        ("LinkedIn", a.get("linkedin")),
        ("GitHub", a.get("github")),
        ("Portfolio", a.get("portfolio")),
        ("Education", ", ".join(str(x) for x in (edu.get("degree"), edu.get("school"), edu.get("year")) if x)),
        ("Key skills", ", ".join(_skills(p))),
        ("Short intro", intro(p)),
    ]
    have = [(k, str(v).strip()) for k, v in rows if v not in (None, "") and str(v).strip()]
    missing = [k for k, v in rows if v in (None, "") or not str(v).strip()]
    return have, missing
