"""HR emails.

Finds application addresses that companies publish (in the job post, or an `email:` you add to a
company in companies.yaml, or one you type on the dashboard), drafts a short note from the real
profile, and sends it from Gmail with the resume attached.

Rules: published addresses only; an address is mailed once, ever; at most EMAIL_DAILY_LIMIT per
24 hours; no follow-ups, so a reply simply gets marked. Without GMAIL_APP_PASSWORD nothing is sent:
everything stays a draft on the dashboard.
"""

import imaplib
import logging
import re
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import httpx
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Event, Job, Match, Outreach, Profile, utcnow
from .scoring import rule_score

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# Addresses in a post that are not for applications.
SKIP_LOCAL = re.compile(r"no-?reply|do-?not-?reply|privacy|gdpr|dpo|legal|compliance|security|abuse|support|"
                        r"accessib|accommodat|disabilit|unsubscribe|press|media|invest|billing|sales|marketing|^info$",
                        re.I)
SKIP_CONTEXT = re.compile(r"accommodat|disabilit|accessib|privacy|data protection|gdpr|fraud|scam|phishing|"
                          r"impersonat|unsolicited|agenc(y|ies)|do not (send|email)", re.I)
SKIP_DOMAIN = re.compile(r"example\.(com|org)|sentry|wixpress|\.(png|jpe?g|gif|svg|webp)$", re.I)
HR_HINT = re.compile(r"hr|career|job|recruit|talent|hiring|resume|cv|people", re.I)

SENT_LIKE = ("sent", "replied", "bounced")
ELIGIBLE = ("new", "approved", "applied")


def valid_email(e: str) -> bool:
    return bool(EMAIL_RE.fullmatch(e or ""))


def find_emails(text: str) -> list[str]:
    """Application addresses published in a job post, HR-looking ones first."""
    out = []
    for m in EMAIL_RE.finditer(text or ""):
        e = m.group(0).strip(".").lower()
        local, _, domain = e.partition("@")
        ctx = text[max(0, m.start() - 200):m.end() + 20]
        if SKIP_LOCAL.search(local) or SKIP_DOMAIN.search(domain) or SKIP_CONTEXT.search(ctx) or e in out:
            continue
        out.append(e)
    return sorted(out, key=lambda e: not HR_HINT.search(e.partition("@")[0]))


def company_emails(path: Path) -> dict[str, str]:
    """`email:` set on a company in companies.yaml (a careers address the company publishes)."""
    try:
        rows = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("companies") or []
    except OSError:
        return {}
    return {r["name"].lower(): r["email"].strip().lower() for r in rows
            if isinstance(r, dict) and r.get("name") and valid_email(str(r.get("email", "")).strip())}


# ---------- writing ---------------------------------------------------------------------------

def _short(text: str, n: int = 170) -> str:
    text = text.strip().rstrip(".")
    if len(text) <= n:
        return text
    cut = max(text.rfind(c, 0, n) for c in (";", ",", " - "))
    return (text[:cut] if cut > 60 else text[:n].rsplit(" ", 1)[0]).rstrip(" ,;-")


def _projects(p: dict, skills: list[str], n: int = 2) -> list[str]:
    want = {k.lower() for k in skills}
    ranked = sorted(p.get("projects") or [], key=lambda pr: -len(want & {x.lower() for x in pr.get("stack") or []}))
    return [f"{pr['name']}: {_short(pr['bullets'][0])}." for pr in ranked[:n] if pr.get("bullets")]


def compose(p: dict, m: Match) -> tuple[str, str]:
    """Subject and body for one job, from profile facts and the job's matched skills only."""
    j, a = m.job, p.get("apply") or {}
    exp = (p.get("experience") or [{}])[0]
    head = p.get("headline", "Software Engineer")
    art = "an" if head[:1].upper() in "AEIOU" else "a"
    from .answers import nice_skills
    skills = nice_skills(p, m.matched_skills or [])[:5]
    years = p.get("years_experience")

    me = f"I'm {art} {head}" + (f" with {years} years of experience" if years is not None else "")
    if exp.get("company"):
        me += f", currently at {exp['company']}"
    lines = ["Hello Hiring Team,", "",
             f"I saw the {j.title} opening at {j.company} and would like to apply. {me.rstrip('.')}."]
    if skills:
        lst = skills[0] if len(skills) == 1 else ", ".join(skills[:-1]) + " and " + skills[-1]
        lines.append(f"I work hands-on with {lst}, which this role asks for.")
    projects = _projects(p, m.matched_skills or [])
    if projects:
        lines += ["", "Recent work:"] + [f"- {x}" for x in projects]
    facts = [x for x in (f"Notice period: {a['notice_period']}" if a.get("notice_period") else "",
                         f"based in {a['city']}" if a.get("city") else "",
                         "open to relocate" if str(a.get("willing_to_relocate", "")).lower() == "yes" else "") if x]
    lines += ["", "My resume is attached." + (f" {', '.join(facts)}." if facts else ""),
              f"Job post: {j.url}", "", "Thank you for your time.", "", p.get("name", "")]
    lines += [x for x in (a.get("phone"), p.get("email"), a.get("github"), a.get("linkedin"), a.get("portfolio")) if x]
    return f"Application for {j.title} - {p.get('name', '')}", "\n".join(lines)


def add_draft(s: Session, prof: Profile, m: Match | None, to: str, source: str) -> Outreach | None:
    """New draft unless this address was already used for this profile."""
    to = to.strip().lower()
    if not valid_email(to) or s.scalar(select(Outreach).where(Outreach.profile_id == prof.id, Outreach.to_email == to)):
        return None
    subject, body = compose(prof.data, m) if m else (f"Application - {prof.name}", "")
    o = Outreach(profile_id=prof.id, match_id=m.id if m else None, to_email=to, source=source, subject=subject, body=body)
    s.add(o)
    s.flush()
    return o


def draft_new(s: Session, prof: Profile, min_score: int | None = None, by_company: dict | None = None) -> int:
    """One draft per good, open job that has a published address not used before."""
    st = get_settings()
    min_score = st.email_min_score if min_score is None else min_score
    by_company = company_emails(st.companies_file) if by_company is None else by_company
    done = set(s.scalars(select(Outreach.match_id).where(Outreach.profile_id == prof.id, Outreach.match_id.is_not(None))))
    rows = [m for m in s.scalars(select(Match).where(Match.profile_id == prof.id, Match.status.in_(ELIGIBLE))).all()
            if m.id not in done and m.job.is_open and m.score >= min_score]
    n = 0
    for m in sorted(rows, key=lambda m: m.score, reverse=True):
        cands = [(e, "post") for e in find_emails(m.job.description or "")]
        if by_company.get(m.job.company.lower()):
            cands.append((by_company[m.job.company.lower()], "company"))
        for e, src in cands:
            if add_draft(s, prof, m, e, src):
                n += 1
                break
    s.commit()
    return n


def add_lead(s: Session, prof: Profile, company: str, title: str, url: str, email: str,
             location: str = "", description: str = "") -> tuple[Outreach | None, str]:
    """A job found by hand (a post that prints an HR email). Saves the job, scores it, drafts the email."""
    email = email.strip().lower()
    if not valid_email(email):
        return None, f"{email} is not an address we email"
    url = url.strip()
    job = s.scalar(select(Job).where(Job.source == "web", Job.external_id == url))
    if not job:
        now = utcnow()
        from .sources.base import fingerprint
        job = Job(source="web", external_id=url, fingerprint=fingerprint(company, title, location),
                  company=company.strip(), title=title.strip()[:300], location=location.strip()[:300], url=url,
                  description=description or f"{title} at {company}. Apply: {email}", first_seen=now, last_seen=now)
        s.add(job)
        s.flush()
    m = s.scalar(select(Match).where(Match.profile_id == prof.id, Match.job_id == job.id))
    if not m:
        rr = rule_score(job, prof.data)
        if not rr.passed:
            s.rollback()
            return None, "skipped: " + "; ".join(rr.reasons[:2] or ["does not fit the profile"])
        m = Match(profile_id=prof.id, job_id=job.id, rule_score=rr.score, reasons=rr.reasons,
                  matched_skills=rr.matched, missing_skills=rr.missing, min_years=rr.min_years, status="approved")
        s.add(m)
        s.flush()
    o = add_draft(s, prof, m, email, "post")
    s.commit()
    return o, "drafted" if o else f"{email} was already emailed"


# ---------- sending ---------------------------------------------------------------------------

def sender(prof: Profile) -> str:
    return (get_settings().gmail_user or prof.data.get("email") or "").strip().lower()


def can_send(prof: Profile) -> str | None:
    """None when this profile's emails can go out, else the reason they stay drafts."""
    st = get_settings()
    if not st.gmail_app_password:
        return "GMAIL_APP_PASSWORD is not set in .env, so emails stay drafts"
    if sender(prof) != (prof.data.get("email") or "").strip().lower():
        return f"GMAIL_USER is {sender(prof)}, not {prof.name}'s email"
    if not prof.data.get("_resume_path"):
        return "resume file is missing"
    return None


def sent_last_day(s: Session) -> int:
    since = utcnow() - timedelta(hours=24)
    return s.scalar(select(func.count()).select_from(Outreach).where(
        Outreach.status.in_(SENT_LIKE), Outreach.sent_at >= since)) or 0


class NoMailbox(Exception):
    """The company's mail server said this address does not exist. Nothing was sent."""


def mail_hosts(domain: str) -> list[str] | None:
    """MX hosts, best first. [] = domain takes no mail. None = could not look it up."""
    try:
        r = httpx.get("https://cloudflare-dns.com/dns-query", params={"name": domain, "type": "MX"},
                      headers={"accept": "application/dns-json"}, timeout=10).json()
    except Exception:
        return None
    if r.get("Status") == 3:  # NXDOMAIN
        return []
    if r.get("Status") != 0:
        return None
    mx = sorted((int(a["data"].split()[0]), a["data"].split()[1].rstrip("."))
                for a in r.get("Answer") or [] if a.get("type") == 15 and len(a["data"].split()) == 2)
    return [h for _, h in mx if h]


MISSING = re.compile(r"5\.1\.[01]|does not exist|no such user|user unknown|unknown user|mailbox unavailable|"
                     r"recipient (address )?rejected|address rejected|not found|invalid recipient|no mailbox", re.I)


def mailbox_status(addr: str) -> tuple[str, str]:
    """Ask the company's mail server whether the mailbox exists, without sending anything.
    ("ok"|"missing"|"unknown", detail). Servers that block home IPs or accept every address give "unknown"."""
    domain = addr.partition("@")[2]
    hosts = mail_hosts(domain)
    if hosts == []:
        return "missing", f"{domain} has no mail server"
    if not hosts:
        return "unknown", "DNS lookup failed"
    for host in hosts[:2]:
        try:
            with smtplib.SMTP(host, 25, timeout=20) as smtp:
                smtp.ehlo("localhost")
                smtp.mail("")
                code, msg = smtp.rcpt(addr)
                text = msg.decode("utf-8", "replace").replace(chr(10), " ")[:200]
                if 200 <= code < 300:
                    fake, _ = smtp.rcpt(f"no-such-person-7q3x9@{domain}")
                    return ("unknown", "server accepts any address") if 200 <= fake < 300 else ("ok", text)
                if code >= 550 and MISSING.search(text) and not re.search(r"spam|block|reputation|policy|5\.7\.", text, re.I):
                    return "missing", f"{code} {text}"
                return "unknown", f"{code} {text}"
        except Exception as e:  # port 25 blocked, timeout
            last = f"{type(e).__name__}: {e}"[:200]
    return "unknown", last


def _deliver(o: Outreach, prof: Profile):
    st = get_settings()
    state, detail = mailbox_status(o.to_email)
    if state == "missing":
        raise NoMailbox(detail)
    msg = EmailMessage()
    msg["From"] = formataddr((prof.name, sender(prof)))
    msg["To"] = o.to_email
    msg["Subject"] = o.subject
    msg["Message-ID"] = make_msgid(domain=sender(prof).partition("@")[2] or None)
    msg.set_content(o.body)
    resume = Path(prof.data["_resume_path"])
    msg.add_attachment(resume.read_bytes(), maintype="application", subtype="pdf",
                       filename=f"{prof.name.replace(' ', '_')}_Resume.pdf")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as smtp:
        smtp.login(sender(prof), st.gmail_app_password.replace(" ", ""))
        smtp.send_message(msg)


def send(s: Session, o: Outreach) -> str:
    """Send one draft. Returns 'sent', 'failed', or why it was held."""
    if o.status != "draft":
        return f"already {o.status}"
    why = can_send(o.profile)
    if why:
        return why
    if sent_last_day(s) >= get_settings().email_daily_limit:
        return f"daily limit of {get_settings().email_daily_limit} reached"
    if not o.body.strip():
        return "the email body is empty"
    try:
        _deliver(o, o.profile)
        o.status, o.sent_at, o.error = "sent", utcnow(), ""
    except NoMailbox as e:  # checked before sending: no bounce, does not use the daily limit
        o.status, o.error = "skipped", f"address does not exist, not sent ({e})"[:500]
    except Exception as e:  # SMTP auth, network, refused address
        o.status, o.error = "failed", str(e)[:500]
        log.warning("email to %s failed: %s", o.to_email, e)
    what = f"{o.match.job.company} - {o.match.job.title}" if o.match else o.to_email
    s.add(Event(profile_id=o.profile_id, match_id=o.match_id, kind="email",
                message=f"{what}: email to {o.to_email} {o.status}" + (f" ({o.error[:120]})" if o.error else "")))
    s.commit()
    return o.status


def send_due(s: Session, profiles: list[Profile]) -> dict:
    out = {"sent": 0, "failed": 0, "skipped": 0, "held": ""}
    ids = [p.id for p in profiles]
    drafts = s.scalars(select(Outreach).where(Outreach.profile_id.in_(ids), Outreach.status == "draft")).all()
    drafts.sort(key=lambda o: o.match.score if o.match else 0, reverse=True)
    for o in drafts:
        r = send(s, o)
        if r in ("sent", "failed", "skipped"):
            out[r] += 1
        elif "daily limit" in r or "GMAIL_APP_PASSWORD" in r:
            out["held"] = r
            break
        else:
            out["held"] = r
    return out


# ---------- replies ---------------------------------------------------------------------------

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def check_replies(s: Session, prof: Profile) -> dict:
    """Mark sent emails whose address wrote back (replied) or that bounced. Reads INBOX only."""
    st = get_settings()
    out = {"replied": 0, "bounced": 0}
    rows = s.scalars(select(Outreach).where(Outreach.profile_id == prof.id, Outreach.status == "sent")).all()
    if not rows or can_send(prof):
        return out
    with imaplib.IMAP4_SSL("imap.gmail.com", timeout=30) as im:
        im.login(sender(prof), st.gmail_app_password.replace(" ", ""))
        im.select("INBOX", readonly=True)
        for o in rows:
            d = o.sent_at
            since = f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year}"
            for kind, crit in (("replied", ["FROM", f'"{o.to_email}"']),
                               ("bounced", ["FROM", '"mailer-daemon"', "TEXT", f'"{o.to_email}"'])):
                typ, data = im.search(None, *crit, "SINCE", since)
                if typ == "OK" and data and data[0].split():
                    o.status = kind
                    o.replied_at = utcnow() if kind == "replied" else None
                    out[kind] += 1
                    what = f"{o.match.job.company} - {o.match.job.title}" if o.match else o.to_email
                    s.add(Event(profile_id=o.profile_id, match_id=o.match_id, kind="email",
                                message=f"{what}: {o.to_email} {kind}"))
                    break
    s.commit()
    return out


def run_outreach(s: Session, profiles: list[Profile], send_now: bool | None = None) -> dict:
    """What the daily schedule calls: check replies, draft for new jobs, send up to the limit."""
    st = get_settings()
    send_now = st.email_auto_send if send_now is None else send_now
    out = {"drafted": 0, "sent": 0, "failed": 0, "replied": 0, "bounced": 0, "note": ""}
    by_company = company_emails(st.companies_file)
    for p in profiles:
        try:
            r = check_replies(s, p)
            out["replied"] += r["replied"]
            out["bounced"] += r["bounced"]
        except Exception as e:
            out["note"] = f"reply check failed: {e}"
        out["drafted"] += draft_new(s, p, by_company=by_company)
    if send_now:
        r = send_due(s, profiles)
        out["sent"], out["failed"] = r["sent"], r["failed"]
        out["note"] = out["note"] or r["held"]
    else:
        out["note"] = out["note"] or "EMAIL_AUTO_SEND is off: drafts only"
    s.add(Event(kind="outreach", message=f"emails: {out['drafted']} drafted, {out['sent']} sent, "
                                         f"{out['replied']} replies" + (f" ({out['note']})" if out["note"] else "")))
    s.commit()
    return out
