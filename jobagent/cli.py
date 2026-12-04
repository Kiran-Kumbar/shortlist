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

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Shortlist: find and score jobs, email HR.")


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


@app.command()
def outreach(profile: str = typer.Option(None, "--profile", "-p"),
             drafts_only: bool = typer.Option(False, "--drafts-only", help="draft, but send nothing")):
    """HR emails: mark replies, draft for good new jobs with a published address, send up to the daily limit."""
    from .outreach import run_outreach

    s = _setup()
    typer.echo(json.dumps(run_outreach(s, active_profiles(s, profile), send_now=False if drafts_only else None), indent=2))


@app.command("check-email")
def check_email(addresses: list[str]):
    """Ask each company's mail server if the mailbox exists. Sends nothing."""
    from .outreach import mailbox_status

    for a in addresses:
        state, detail = mailbox_status(a.strip().lower())
        typer.echo(f"{state:8} {a}  {detail[:120]}")


@app.command("add-lead")
def add_lead_cmd(company: str, title: str, url: str, email: str,
                 location: str = typer.Option("", "--location"), description: str = typer.Option("", "--description"),
                 profile: str = typer.Option(None, "--profile", "-p")):
    """A job post found on the web that prints an HR email: save it and draft the email (not sent)."""
    from .outreach import add_lead

    s = _setup()
    for prof in active_profiles(s, profile):
        o, msg = add_lead(s, prof, company, title, url, email, location, description)
        typer.echo(f"{prof.slug}: {company} - {title} -> {email}: {msg}" + (f" (score {o.match.score})" if o else ""))


@app.command()
def daily(profile: str = typer.Option(None, "--profile", "-p")):
    """run + outreach: what the Windows scheduled task calls once a day."""
    from .outreach import run_outreach

    s = _setup()
    st = get_settings()
    profs = active_profiles(s, profile)
    typer.echo(json.dumps(run_find(s, load_companies(st.companies_file), profs, st.http_timeout), indent=2))
    typer.echo(json.dumps(run_score(s, profs, get_llm(), st.llm_score_limit), indent=2))
    typer.echo(json.dumps(run_outreach(s, profs), indent=2))


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000):
    """Start the dashboard."""
    import uvicorn

    _setup()
    uvicorn.run("jobagent.web.app:app", host=host, port=port)


if __name__ == "__main__":
    app()
