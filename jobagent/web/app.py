"""Dashboard: job list, job detail with copy-ready details, HR emails, activity.
One profile at a time, switch with ?p=slug."""

import hashlib
import hmac
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from .. import answers as ans
from .. import outreach as mail
from ..config import ROOT, get_settings
from ..db import init_db, new_session
from ..details import details
from ..models import STATUSES, Answer, Event, Match, Outreach, Profile, utcnow

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
security = HTTPBasic(auto_error=False)


SESSION_COOKIE = "shortlist_session"
SESSION_DAYS = 60
OPEN_PATHS = {"/login", "/logout"}


def _session_key() -> bytes:
    """Random key kept in data/ so logins survive a restart. Delete the file to log every device out."""
    f = ROOT / "data" / ".session_key"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_hex(32), encoding="utf-8")
    return f.read_text(encoding="utf-8").strip().encode()


def _token() -> str:
    """Same token on every device. Changing the user or password logs every device out."""
    st = get_settings()
    return hmac.new(_session_key(), f"{st.dashboard_user}:{st.dashboard_password}".encode(), hashlib.sha256).hexdigest()


def _logged_in(request: Request, creds: HTTPBasicCredentials | None) -> bool:
    st = get_settings()
    cookie = request.cookies.get(SESSION_COOKIE, "")
    if cookie and secrets.compare_digest(cookie, _token()):
        return True
    return bool(creds and secrets.compare_digest(creds.username, st.dashboard_user)
                and secrets.compare_digest(creds.password, st.dashboard_password))


def auth(request: Request, creds: HTTPBasicCredentials | None = Depends(security)):
    if not get_settings().dashboard_password or request.url.path in OPEN_PATHS:
        return  # no password set: local use only
    if _logged_in(request, creds):
        return
    if request.url.path == "/health":
        raise HTTPException(401)
    nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    raise HTTPException(303, headers={"Location": f"/login?next={quote(nxt)}"})


def _safe_next(nxt: str) -> str:
    return nxt if nxt.startswith("/") and not nxt.startswith("//") and not nxt.startswith("/\\") else "/"


def db():
    s = new_session()
    try:
        yield s
    finally:
        s.close()


@asynccontextmanager
async def lifespan(_app):
    init_db()
    yield


app = FastAPI(title="Shortlist", dependencies=[Depends(auth)], lifespan=lifespan)


def _profile(s, slug: str | None) -> Profile | None:
    q = select(Profile).where(Profile.active.is_(True))
    if slug:
        q = q.where(Profile.slug == slug)
    return s.scalars(q.order_by(Profile.id)).first()


def _ctx(request, s, p, **kw):
    profiles = s.scalars(select(Profile).where(Profile.active.is_(True)).order_by(Profile.id)).all()
    return {"profile": p, "profiles": profiles, "statuses": STATUSES,
            "logout": bool(get_settings().dashboard_password), **kw}


QUEUE_TABS = {
    "new": ["new"], "approved": ["approved"], "needs": ["needs_you", "applying"], "applied": ["applied", "interview", "offer"],
    "rejected": ["rejected", "failed", "closed"],
}


@app.get("/", response_class=HTMLResponse)
def queue(request: Request, p: str | None = None, tab: str = "new", min_score: int = 0, s=Depends(db)):
    prof = _profile(s, p)
    if prof is None:
        return templates.TemplateResponse(request, "empty.html", _ctx(request, s, None))
    counts = dict(s.execute(select(Match.status, func.count()).where(Match.profile_id == prof.id)
                            .group_by(Match.status)).all())
    tab_counts = {t: sum(counts.get(x, 0) for x in sts) for t, sts in QUEUE_TABS.items()}
    rows = s.scalars(select(Match).where(Match.profile_id == prof.id,
                                         Match.status.in_(QUEUE_TABS.get(tab, ["new"])))).all()
    if min_score:
        rows = [m for m in rows if m.score >= min_score]
    rows.sort(key=lambda m: (m.llm_score is not None, m.score), reverse=True)
    mails = dict(s.execute(select(Outreach.match_id, Outreach.status).where(Outreach.profile_id == prof.id,
                                                                           Outreach.match_id.is_not(None))).all())
    return templates.TemplateResponse(request, "queue.html", _ctx(
        request, s, prof, rows=rows[:300], mails=mails, tab=tab, tab_counts=tab_counts, min_score=min_score,
        total=len(rows), stats={"applied": tab_counts["applied"],
                                "interview": counts.get("interview", 0) + counts.get("offer", 0)}))


@app.get("/match/{mid}", response_class=HTMLResponse)
def detail(request: Request, mid: int, s=Depends(db)):
    m = s.get(Match, mid)
    if not m:
        raise HTTPException(404)
    events = s.scalars(select(Event).where(Event.match_id == mid).order_by(Event.id.desc())).all()
    rows, missing = details(m.profile.data)
    emails = s.scalars(select(Outreach).where(Outreach.match_id == mid).order_by(Outreach.id)).all()
    found = [e for e in mail.find_emails(m.job.description or "") if e not in {o.to_email for o in emails}]
    return templates.TemplateResponse(request, "detail.html", _ctx(
        request, s, m.profile, m=m, j=m.job, events=events, rows=rows, missing=missing, emails=emails, found=found,
        has_resume=bool(m.profile.data.get("_resume_path")),
        answers=[(a.id, ans.fill(a.question, m), ans.fill(a.answer, m)) for a in ans.ensure(s, m.profile)]))


@app.post("/match/{mid}/status")
def set_status(mid: int, status: str = Form(...), notes: str = Form(None), back: str = Form("detail"),
               s=Depends(db)):
    m = s.get(Match, mid)
    if not m or status not in STATUSES:
        raise HTTPException(400)
    old = m.status
    m.status = status
    if notes is not None:
        m.notes = notes
    if status == "applied" and not m.applied_at:
        m.applied_at = utcnow()
    s.add(Event(profile_id=m.profile_id, match_id=m.id, kind="status",
                message=f"{m.job.company} - {m.job.title}: {old} -> {status}"))
    s.commit()
    tab = next((t for t, sts in QUEUE_TABS.items() if old in sts), "new")
    msg = quote(f"{m.job.title} moved to {status}")
    url = f"/?p={m.profile.slug}&tab={tab}&msg={msg}" if back == "queue" else f"/match/{mid}?msg={msg}"
    return RedirectResponse(url, status_code=303)


@app.get("/resume")
def resume(p: str | None = None, s=Depends(db)):
    prof = _profile(s, p)
    path = prof.data.get("_resume_path") if prof else ""
    if not path or not Path(path).is_file():
        raise HTTPException(404, "No resume file in the profile folder")
    return FileResponse(path, media_type="application/pdf", filename=f"{prof.name.replace(' ', '_')}_Resume.pdf")


# ---------- HR emails --------------------------------------------------------------------------

EMAIL_TABS = {"draft": ["draft"], "sent": ["sent"], "replied": ["replied"], "other": ["failed", "bounced", "skipped"]}


@app.get("/emails", response_class=HTMLResponse)
def emails(request: Request, p: str | None = None, tab: str = "draft", s=Depends(db)):
    prof = _profile(s, p)
    if prof is None:
        return templates.TemplateResponse(request, "empty.html", _ctx(request, s, None))
    counts = dict(s.execute(select(Outreach.status, func.count()).where(Outreach.profile_id == prof.id)
                            .group_by(Outreach.status)).all())
    tab_counts = {t: sum(counts.get(x, 0) for x in sts) for t, sts in EMAIL_TABS.items()}
    rows = s.scalars(select(Outreach).where(Outreach.profile_id == prof.id, Outreach.status.in_(EMAIL_TABS.get(tab, ["draft"])))
                     .order_by(Outreach.sent_at.desc(), Outreach.id.desc())).all()
    st = get_settings()
    return templates.TemplateResponse(request, "emails.html", _ctx(
        request, s, prof, rows=rows, tab=tab, tab_counts=tab_counts, blocked=mail.can_send(prof),
        sender=mail.sender(prof), today=mail.sent_last_day(s), limit=st.email_daily_limit,
        min_score=st.email_min_score, auto=st.email_auto_send))


def _back(o: Outreach, back: str, msg: str):
    url = f"/match/{o.match_id}" if back == "match" and o.match_id else f"/emails?p={o.profile.slug}&tab={back if back in EMAIL_TABS else 'draft'}"
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}msg={quote(msg)}", status_code=303)


@app.post("/emails/draft")
def emails_draft(p: str = Form(...), s=Depends(db)):
    prof = _profile(s, p)
    if not prof:
        raise HTTPException(404)
    n = mail.draft_new(s, prof)
    msg = f"{n} new draft{'s' if n != 1 else ''}" if n else "No new published HR addresses in the current jobs"
    return RedirectResponse(f"/emails?p={prof.slug}&msg={quote(msg)}", status_code=303)


@app.post("/match/{mid}/email")
def match_email(mid: int, to: str = Form(...), s=Depends(db)):
    m = s.get(Match, mid)
    if not m:
        raise HTTPException(404)
    o = mail.add_draft(s, m.profile, m, to, "manual")
    s.commit()
    msg = "Draft ready below. Check it, then Send." if o else (
        "That is not a valid email address" if not mail.valid_email(to.strip()) else "This address already has an email")
    return RedirectResponse(f"/match/{mid}?msg={quote(msg)}#email", status_code=303)


@app.post("/email/{oid}")
def email_save(oid: int, subject: str = Form(...), body: str = Form(...), back: str = Form("draft"), s=Depends(db)):
    o = s.get(Outreach, oid)
    if not o or o.status != "draft":
        raise HTTPException(400, "Only drafts can be edited")
    o.subject, o.body = subject.strip()[:300], "\n".join(body.splitlines()).strip()
    s.commit()
    return _back(o, back, "Draft saved")


@app.post("/email/{oid}/send")
def email_send(oid: int, back: str = Form("draft"), s=Depends(db)):
    o = s.get(Outreach, oid)
    if not o:
        raise HTTPException(404)
    r = mail.send(s, o)
    msg = {"sent": f"Sent to {o.to_email}", "failed": f"Gmail refused it: {o.error[:140]}"}.get(r, f"Not sent: {r}")
    return _back(o, back, msg)


@app.post("/email/{oid}/skip")
def email_skip(oid: int, back: str = Form("draft"), s=Depends(db)):
    o = s.get(Outreach, oid)
    if not o or o.status not in ("draft", "failed"):
        raise HTTPException(400)
    o.status = "skipped"
    s.commit()
    return _back(o, back, f"Skipped {o.to_email}. It will not be emailed.")


# ---------- form answers ------------------------------------------------------------------------

def _clean(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


@app.get("/answers", response_class=HTMLResponse)
def answers(request: Request, p: str | None = None, s=Depends(db)):
    prof = _profile(s, p)
    if prof is None:
        return templates.TemplateResponse(request, "empty.html", _ctx(request, s, None))
    return templates.TemplateResponse(request, "answers.html", _ctx(
        request, s, prof, rows=ans.ensure(s, prof), placeholders=ans.PLACEHOLDERS))


@app.post("/answers/add")
def answer_add(p: str = Form(...), question: str = Form(...), answer: str = Form(""), s=Depends(db)):
    prof = _profile(s, p)
    if not prof or not question.strip():
        raise HTTPException(400)
    last = max([a.position for a in ans.ensure(s, prof)] or [0])
    s.add(Answer(profile_id=prof.id, question=question.strip()[:300],
                 answer=_clean(answer), position=last + 10))
    s.commit()
    return RedirectResponse(f"/answers?p={prof.slug}&msg={quote('Question added')}#end", status_code=303)


@app.post("/answer/{aid}")
def answer_save(aid: int, question: str = Form(...), answer: str = Form(""), s=Depends(db)):
    a = s.get(Answer, aid)
    if not a or not question.strip():
        raise HTTPException(400)
    a.question, a.answer = question.strip()[:300], _clean(answer)
    s.commit()
    return RedirectResponse(f"/answers?p={a.profile.slug}&msg={quote('Saved')}#a{aid}", status_code=303)


@app.post("/answer/{aid}/delete")
def answer_delete(aid: int, s=Depends(db)):
    a = s.get(Answer, aid)
    if not a:
        raise HTTPException(404)
    slug = a.profile.slug
    s.delete(a)
    s.commit()
    return RedirectResponse(f"/answers?p={slug}&msg={quote('Question removed')}", status_code=303)


@app.get("/how", response_class=HTMLResponse)
def how(request: Request, p: str | None = None, s=Depends(db)):
    return templates.TemplateResponse(request, "how.html", _ctx(request, s, _profile(s, p)))


@app.get("/activity", response_class=HTMLResponse)
def activity(request: Request, p: str | None = None, s=Depends(db)):
    prof = _profile(s, p)
    q = select(Event).order_by(Event.id.desc()).limit(300)
    if prof:
        q = q.where((Event.profile_id == prof.id) | (Event.profile_id.is_(None)))
    return templates.TemplateResponse(request, "activity.html", _ctx(request, s, prof, events=s.scalars(q).all()))


@app.get("/health")
def health(s=Depends(db)):
    last = s.scalars(select(Event).where(Event.kind == "find").order_by(Event.id.desc())).first()
    return {"ok": True, "last_find": last.created_at.isoformat() if last else None}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", error: str = ""):
    if not get_settings().dashboard_password or _logged_in(request, None):
        return RedirectResponse(_safe_next(next), status_code=303)
    return templates.TemplateResponse(request, "login.html", {"next": _safe_next(next), "error": error,
                                                              "user": get_settings().dashboard_user})


@app.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    st = get_settings()
    ok = secrets.compare_digest(username.strip().encode(), st.dashboard_user.encode())         and secrets.compare_digest(password.encode(), st.dashboard_password.encode())
    if not ok:
        time.sleep(1)  # slows down password guessing
        return RedirectResponse(f"/login?next={quote(_safe_next(next))}&error=1", status_code=303)
    r = RedirectResponse(_safe_next(next), status_code=303)
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    r.set_cookie(SESSION_COOKIE, _token(), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=https)
    return r


@app.get("/logout")
def logout():
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie(SESSION_COOKIE)
    return r
