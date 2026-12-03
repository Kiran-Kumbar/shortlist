"""Hard filters: location, title, seniority, experience and freshness. Pure functions, easy to test."""

import re
from datetime import datetime, timedelta

from .sources.base import RawJob

INDIA = re.compile(
    r"\b(india|bengaluru|bangalore|pune|mumbai|navi mumbai|thane|hyderabad|chennai|delhi|new delhi|ncr|"
    r"gurgaon|gurugram|noida|kolkata|ahmedabad|kochi|cochin|jaipur|indore|chandigarh|coimbatore|"
    r"trivandrum|thiruvananthapuram|mysore|mysuru|belagavi|belgaum|hubli|goa|nagpur|vadodara|"
    r"bhubaneswar|visakhapatnam|mangalore|mangaluru|lucknow)\b", re.I)
GLOBAL_REMOTE = re.compile(r"\b(anywhere|worldwide|global|globally|apac|asia)\b", re.I)
OTHER_REGION = re.compile(
    r"\b(us|usa|united states|canada|uk|united kingdom|europe|emea|germany|france|spain|latam|"
    r"brazil|mexico|australia|japan|singapore|americas|north america|ireland|netherlands|poland)\b", re.I)

DEFAULT_SENIORITY_EXCLUDE = ["staff", "principal", "director", "head of", "vp", "vice president",
                             "manager", "architect", "distinguished", "fellow", "chief"]
DEFAULT_TITLE_EXCLUDE = ["sales", "account executive", "recruiter", "talent", "marketing", "legal",
                         "counsel", "finance", "accountant", "hr ", "human resources", "customer success",
                         "support specialist", "business development", "partnerships", "copywriter",
                         "intern", "phd", "researcher", "support engineer", "technical support",
                         "developer relations", "developer advocate", "devrel", "designer"]
SENIOR = re.compile(r"\b(senior|sr\.?|lead|iii|iv)\b|\b(?:engineer|sde|developer|swe)[\s-]*(?:3|4|5)\b", re.I)


def _has_phrase(text: str, phrase: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", text.lower()) is not None


def location_ok(job: RawJob, prefs: dict) -> bool:
    loc = (job.location or "").strip()
    if (getattr(job, "extra", None) or {}).get("country_code", "").upper() == "IN" or INDIA.search(loc):
        return True
    if not prefs.get("accept_global_remote", True):
        return False
    if job.remote or "remote" in loc.lower():
        if GLOBAL_REMOTE.search(loc):
            return True
        # bare "Remote" with no region named: keep, the LLM check catches US-only wording
        stripped = re.sub(r"[^a-z]", "", loc.lower())
        return stripped in ("", "remote", "fullyremote") and not OTHER_REGION.search(job.title)
    return False


def title_ok(title: str, prefs: dict) -> tuple[bool, str]:
    t = title.lower()
    base = DEFAULT_TITLE_EXCLUDE if prefs.get("use_default_excludes", True) else []
    for word in [*base, *prefs.get("titles_exclude", [])]:
        if _has_phrase(t, word.strip()):
            return False, f"title has '{word.strip()}'"
    for word in prefs.get("seniority_exclude", DEFAULT_SENIORITY_EXCLUDE if prefs.get("exclude_senior", True) else []):
        if _has_phrase(t, word):
            return False, f"too senior ('{word}')"
    if prefs.get("exclude_senior", True) and SENIOR.search(title):
        return False, "senior title"
    incl = prefs.get("titles_include", [])
    if incl and not any(_has_phrase(t, w) for w in incl):
        return False, "title not in target roles"
    return True, ""


_EXP_PATTERNS = [
    # "2-4 years", "2 to 4 yrs", "3+ years"
    re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|–|—|to)\s*\d{1,2}\s*\+?\s*(?:years?|yrs?)", re.I),
    re.compile(r"(?:minimum|min\.?|at least|over|more than)\s*(?:of\s*)?(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I),
    re.compile(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)['’]?\s*(?:of\s+)?(?:[\w/+#.-]+\s+){0,5}?(?:experience|exp\b)", re.I),
]


def min_years(text: str) -> int | None:
    """Best guess of the minimum years of experience a posting asks for."""
    text = text or ""
    found = []
    for i, pat in enumerate(_EXP_PATTERNS):
        for m in pat.finditer(text):
            n = int(m.group(1))
            if 0 <= n <= 15:
                found.append(n)
        if i == 0:  # "2-4 years experience": count the 2, don't let later patterns read the 4
            text = pat.sub(" ", text)
    return max(found) if found else None


def fresh_ok(posted_at: datetime | None, max_age_days: int, now: datetime | None = None) -> bool:
    if posted_at is None:
        return True
    now = now or datetime.utcnow()
    return now - posted_at <= timedelta(days=max_age_days)


SCAM = re.compile(r"registration fee|security deposit|pay(?:ment)? (?:to|for) (?:apply|training)\b|"
                  r"refundable deposit|whatsapp only|earn \d+k? (?:per|a) day", re.I)
# real companies warn "we will never ask for a payment to apply" - that sentence is not a red flag
NEGATED = re.compile(r"\b(never|not|no one|nobody|don't|do not|won't|will not|beware|fraud|scam)\b", re.I)


def scam_flags(text: str) -> list[str]:
    flags = set()
    for sentence in re.split(r"(?<=[.!?\n])\s+", text or ""):
        if NEGATED.search(sentence):
            continue
        flags |= {m.group(0).lower() for m in SCAM.finditer(sentence)}
    return sorted(flags)


def prefilter(job: RawJob, prefs: dict) -> bool:
    """Cheap check on title + location only, used before fetching full descriptions."""
    return location_ok(job, prefs) and title_ok(job.title, prefs)[0]
