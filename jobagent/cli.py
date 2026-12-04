"""Command line.  jobagent --help"""

import json
import logging
import sys
from pathlib import Path

import typer
from sqlalchemy import select

from .config import get_settings
from .db import init_db, new_session
from .finder import load_companies, run_find, run_score
from .llm import get_llm
from .models import Match
from .profiles import active_profiles, sync_profiles

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Job agent: find, score, approve.")


def _setup():
    for stream in (sys.stdout, sys.stderr):  # Windows consoles choke on ✱ and friends
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init_db()
    s = new_session()
    sync_profiles(s, get_settings().profiles_dir)
    return s


@app.command()
def init():
    """Create tables and load profiles/*/profile.yaml."""
    s = _setup()
    names = [p.slug for p in active_profiles(s)]
    typer.echo(f"db: {get_settings().db_url.split('@')[-1]}\nprofiles: {names or 'none'}")


@app.command()
def profiles():
    """Reload every profile YAML into the DB and list them."""
    s = _setup()
    for p in active_profiles(s):
        prefs = p.data.get("preferences", {})
        typer.echo(f"{p.slug:15} {p.name:25} {p.data.get('years_experience')} yrs  "
                   f"roles={prefs.get('titles_include', [])[:4]}")


@app.command()
def find(profile: str = typer.Option(None, "--profile", "-p", help="only this profile slug")):
    """Fetch jobs from every board in companies.yaml and create matches."""
    s = _setup()
    st = get_settings()
    out = run_find(s, load_companies(st.companies_file), active_profiles(s, profile), st.http_timeout)
    typer.echo(json.dumps(out, indent=2))


@app.command()
def score(profile: str = typer.Option(None, "--profile", "-p"),
          limit: int = typer.Option(None, help="max LLM calls per profile")):
    """LLM-score the best unscored matches (needs GROQ_API_KEY)."""
    s = _setup()
    st = get_settings()
    typer.echo(json.dumps(run_score(s, active_profiles(s, profile), get_llm(), limit or st.llm_score_limit), indent=2))


@app.command()
def run(profile: str = typer.Option(None, "--profile", "-p")):
    """find + score in one go (this is what the scheduler calls)."""
    s = _setup()
    st = get_settings()
    profs = active_profiles(s, profile)
    typer.echo(json.dumps(run_find(s, load_companies(st.companies_file), profs, st.http_timeout), indent=2))
    typer.echo(json.dumps(run_score(s, profs, get_llm(), st.llm_score_limit), indent=2))


@app.command("top")
def top(profile: str = typer.Option(None, "--profile", "-p"), n: int = typer.Option(20, "-n"),
        status: str = "new"):
    """Print the best matches in the terminal."""
    s = _setup()
    for p in active_profiles(s, profile):
        typer.echo(f"\n== {p.name} ==")
        rows = s.scalars(select(Match).where(Match.profile_id == p.id, Match.status == status)).all()
        rows.sort(key=lambda m: m.score, reverse=True)
        for m in rows[:n]:
            j = m.job
            llm = f"llm {m.llm_score:3} {m.verdict:5}" if m.llm_score is not None else "llm   -      "
            typer.echo(f"{m.score:3}  rule {m.rule_score:3}  {llm}  {j.company[:14]:14} | {j.title[:55]:55} | {j.location[:30]}")


@app.command("companies-check")
def companies_check():
    """Hit every board once and print job counts (to verify slugs after editing companies.yaml)."""
    from .finder import fetch_all
    from .filters import INDIA

    st = get_settings()
    res = fetch_all(load_companies(st.companies_file), keep=lambda j: False, timeout=st.http_timeout)
    for r in sorted(res, key=lambda r: r.company.name.lower()):
        if r.error:
            typer.echo(f"FAIL {r.company.name:20} {r.error}")
        else:
            india = sum(1 for j in r.jobs if INDIA.search(j.location or "") or j.extra.get("country_code") == "IN")
            typer.echo(f"ok   {r.company.name:20} {len(r.jobs):5} jobs  {india:4} india")


def _board_slugs() -> dict:
    return {c.name.lower(): c.slug for c in load_companies(get_settings().companies_file)}


@app.command()
def apply(profile: str = typer.Option(None, "--profile", "-p"),
          match: int = typer.Option(None, "--match", "-m", help="only this match id"),
          limit: int = typer.Option(None, "-n", help="at most this many jobs"),
          auto: bool = typer.Option(False, "--auto", help="submit by itself when every required field is filled"),
          needs: bool = typer.Option(False, "--needs", help="only the jobs saved as 'needs you'")):
    """Open approved jobs in Chrome and fill them from the profile. Default: you press Submit.
    --auto: submits complete forms itself; anything missing (CTC, captcha, custom question) is saved as 'needs you'."""
    from .apply import run_apply

    s = _setup()
    if match:
        rows = [m for m in [s.get(Match, match)] if m]
    else:
        ids = [p.id for p in active_profiles(s, profile)]
        rows = s.scalars(select(Match).where(Match.profile_id.in_(ids), Match.status == ("needs_you" if needs else "approved"))).all()
        rows.sort(key=lambda m: m.score, reverse=True)
    rows = rows[:limit] if limit else rows
    if not rows:
        typer.echo("nothing approved. Approve jobs on the dashboard first.")
        raise typer.Exit()
    typer.echo(f"{len(rows)} job(s). " + ("Auto mode: complete forms are submitted, the rest saved as 'needs you'."
               if auto else "Each opens in Chrome: check the form, press Submit, or close the tab to skip."))
    typer.echo(json.dumps(run_apply(s, rows, _board_slugs(), auto=auto), indent=2))


@app.command("apply-preview")
def apply_preview(match: list[int] = typer.Option(..., "--match", "-m")):
    """Dry run: show what the helper would type into these forms. Types and sends nothing."""
    from .apply import apply_target, job_in_india, preview

    s = _setup()
    slugs = _board_slugs()
    for mid in match:
        m = s.get(Match, mid)
        typer.echo(f"\n== {m.job.company} - {m.job.title}")
        for r in preview([apply_target(m.job, slugs)], m.profile, job_in_india(m.job)):
            flag = "*" if r["required"] else " "
            typer.echo(f" {flag} {r['kind']:8} {r['label'][:60]:60} -> {r['value'] if r['value'] else '(you)'}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000):
    """Start the dashboard."""
    import uvicorn

    _setup()
    uvicorn.run("jobagent.web.app:app", host=host, port=port)


if __name__ == "__main__":
    app()
