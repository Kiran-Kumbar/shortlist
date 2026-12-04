"""Dashboard: approval queue, job detail, tracker, activity. One profile at a time, switch with ?p=slug."""

import secrets
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from ..apply import run_state
from ..config import ROOT, get_settings
from ..db import init_db, new_session
from ..models import STATUSES, Event, Match, Profile, utcnow

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
security = HTTPBasic(auto_error=False)


def auth(creds: HTTPBasicCredentials | None = Depends(security)):
    st = get_settings()
    if not st.dashboard_password:
        return  # local use; set DASHBOARD_PASSWORD before exposing it
    ok = creds and secrets.compare_digest(creds.username, st.dashboard_user) \
        and secrets.compare_digest(creds.password, st.dashboard_password)
    if not ok:
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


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
    run = run_state()
    if not (run and run["running"]):  # helper gone: nothing can still be "applying"
        stuck = s.scalars(select(Match).where(Match.status == "applying")).all()
        for m in stuck:
            m.status = "approved"
        if stuck:
            s.commit()
    return {"profile": p, "profiles": profiles, "statuses": STATUSES, "run": run,
            "apply_helper": get_settings().apply_helper, **kw}


QUEUE_TABS = {
    "new": ["new"], "approved": ["approved", "applying", "needs_you"], "applied": ["applied", "interview", "offer"],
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
    return templates.TemplateResponse(request, "queue.html", _ctx(
        request, s, prof, rows=rows[:300], tab=tab, tab_counts=tab_counts, min_score=min_score,
        total=len(rows), stats={"applied": tab_counts["applied"],
                                "interview": counts.get("interview", 0) + counts.get("offer", 0)}))


@app.get("/match/{mid}", response_class=HTMLResponse)
def detail(request: Request, mid: int, s=Depends(db)):
    m = s.get(Match, mid)
    if not m:
        raise HTTPException(404)
    events = s.scalars(select(Event).where(Event.match_id == mid).order_by(Event.id.desc())).all()
    return templates.TemplateResponse(request, "detail.html", _ctx(request, s, m.profile, m=m, j=m.job, events=events))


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


def _spawn(args: list[str]):
    """Start the apply helper as its own process so the dashboard never waits on Chrome."""
    if not get_settings().apply_helper:
        raise HTTPException(403, "apply_helper is off")
    st = run_state()
    if st and st["running"]:
        raise HTTPException(409, "An apply run is already going. Finish or close it in Chrome first.")
    log = open(ROOT / "data" / "apply.log", "ab")
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS) if sys.platform == "win32" else 0
    subprocess.Popen([sys.executable, "-m", "jobagent.cli", "apply", *args], cwd=ROOT, stdout=log,
                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                     start_new_session=sys.platform != "win32")


@app.post("/match/{mid}/apply")
def apply_match(mid: int, s=Depends(db)):
    m = s.get(Match, mid)
    if not m or m.status not in ("approved", "applying", "needs_you"):
        raise HTTPException(400, "Only approved jobs can be applied to")
    _spawn(["--match", str(mid)])
    msg = quote(f"Opening {m.job.company} form in Chrome. Check it, then press Submit there.")
    return RedirectResponse(f"/?p={m.profile.slug}&tab=approved&msg={msg}", status_code=303)


@app.post("/apply-all")
def apply_all(p: str = Form(...), s=Depends(db)):
    prof = _profile(s, p)
    if not prof:
        raise HTTPException(404)
    _spawn(["-p", prof.slug, "--auto"])
    msg = quote("Auto-apply started on the PC. Complete forms get submitted; the rest are saved as 'needs you'.")
    return RedirectResponse(f"/?p={prof.slug}&tab=approved&msg={msg}", status_code=303)


@app.post("/apply-needs")
def apply_needs(p: str = Form(...), s=Depends(db)):
    prof = _profile(s, p)
    if not prof:
        raise HTTPException(404)
    _spawn(["-p", prof.slug, "--needs"])
    msg = quote("Opening the forms that need you in Chrome on the PC. Fill the orange fields, press Submit.")
    return RedirectResponse(f"/?p={prof.slug}&tab=approved&msg={msg}", status_code=303)


@app.get("/match/{mid}/proof")
def proof(mid: int, s=Depends(db)):
    m = s.get(Match, mid)
    path = Path(m.proof_path) if m and m.proof_path else None
    if not path or not path.is_file() or (ROOT / "data" / "proof").resolve() not in path.resolve().parents:
        raise HTTPException(404)
    return FileResponse(path)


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
