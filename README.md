# Shortlist (job agent)

Finds fresh jobs on 52 company career boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable), keeps the ones that fit each person's profile, scores them, and puts them in a dashboard queue to approve or reject. Several people can use one install. Each person is a folder.

## Setup

```powershell
cd D:\work123\job-agent
uv venv .venv
uv pip install -e ".[dev]"
copy .env.example .env      # then fill in GROQ_API_KEY etc. yourself
.venv\Scripts\jobagent init
```

`.env` keys:

| key | needed | what it does |
|---|---|---|
| `GROQ_API_KEY` | optional | AI scoring of the top matches. Without it you get rule scores only. |
| `GROQ_MODEL` | optional | default `llama-3.3-70b-versatile` |
| `LLM_SCORE_LIMIT` | optional | how many jobs per person the AI scores in one run (default 40) |
| `DATABASE_URL` | optional | empty = SQLite at `data/jobagent.db`; or a Neon Postgres URL |
| `DASHBOARD_PASSWORD` | when exposed | turns on a login for the dashboard (user `DASHBOARD_USER`, default `admin`) |

## Add a person

1. Copy `profiles/example` to `profiles/<name>` (for example `profiles/priya`).
2. Edit `profile.yaml`: skills, years, projects, target titles, cities. Put their `resume.pdf` next to it.
3. Set `active: true`, then run `jobagent profiles`.

Folders that start with `_` are skipped. `profiles/*` is gitignored (except the example), so nobody's personal data goes to GitHub.

## Commands

| command | what it does |
|---|---|
| `jobagent profiles` | load or refresh every `profiles/*/profile.yaml` |
| `jobagent find [-p slug]` | fetch all boards, store new jobs, close removed ones, match per person |
| `jobagent score [-p slug] [--limit N]` | AI score for the best rule matches |
| `jobagent run [-p slug]` | profiles + find + score in one go (use this on a schedule) |
| `jobagent top [-p slug] [-n 20] [--status new]` | print the best matches in the terminal |
| `jobagent companies-check` | test that every board in `companies.yaml` still answers |
| `jobagent apply [-p slug] [-m id] [-n N]` | open approved jobs in Chrome and fill the forms; you press Submit |
| `jobagent apply --auto [-p slug]` | fill and submit complete forms by itself; the rest become "needs you" |
| `jobagent apply --needs [-p slug]` | open the "needs you" jobs, filled, for you to finish |
| `jobagent apply-preview -m ID` | dry run: show what it would fill, types nothing |
| `jobagent serve [--host] [--port 8000]` | dashboard at http://127.0.0.1:8000 |

## How a job gets scored

1. **Prefilter:** title and location only (India cities, or global remote).
2. **Hard checks:** freshness (`max_job_age_days`), asked years ≤ your years + `max_years_gap`, scam wording, senior or excluded titles.
3. **Rule score (0-100):** 50% skills (how many of your skills the post names), 20% title, 20% experience, 10% location. A job needs at least `min_rule_score`.
4. **AI score:** Groq reads the full post and your profile and returns a score, a verdict, reasons and red flags. A "skip" verdict with red flags is moved to rejected, and the reason goes in its notes.

## Applying (after you approve)

1. Approved tab → **Apply now** on one job, or **Apply to all**. (Same as `jobagent apply`.)
2. Chrome opens on the PC that runs the dashboard, with its own profile in `data/browser`. Sign-ins you make there are kept.
3. It opens the real form (Greenhouse, Lever, Ashby, SmartRecruiters, Workable), fills name, email, phone, city, links, company, years, notice period, uploads `resume.pdf`, and answers the standard questions (sponsorship, relocation, country, "worked here before", demographic → decline). It fills new fields as they appear, so multi-step forms work.
4. Required fields it left empty get an orange outline: usually CTC, LinkedIn and custom questions. Fill them, check, press the form's **Submit**.
5. When the page says the application was received, the job moves to **Applied** with a screenshot in `data/proof/` and the date. Close the tab to skip a job (it stays Approved). 30 minutes per form max.

**Auto-apply** (the dashboard button, or `--auto`): when every required field is filled and no captcha shows, it presses Submit itself, saves the filled form as `data/proof/<id>-form.png` and the confirmation as `<id>.png`. Anything missing puts the job in **needs you** with the reason.

It never submits a form with an empty required field, never solves or dodges captchas, never ticks consent/NDA/agreement boxes, never writes free-text answers. Answers come from the `apply:` block in `profile.yaml`. Set `APPLY_HELPER=false` in `.env` to hide the buttons (for example on a server). Log: `data/apply.log`.

## Dashboard

Called **Shortlist**. Pages: Jobs (To review / Approved / Applied / Rejected), Activity, How it works. Switch person with the dropdown (`?p=slug`). The job page has the full post, the reasons, the status, your notes and the submission proof. `/health` gives the time of the last run.

## Open the dashboard on your own domain (Cloudflare Tunnel)

No port forwarding, free HTTPS, the PC's IP stays hidden. The domain's DNS must be on Cloudflare (free plan is fine).

1. Set a password first, in `.env`: `DASHBOARD_PASSWORD=...` (user is `admin` unless `DASHBOARD_USER` is set).
2. Install: `winget install --id Cloudflare.cloudflared`
3. `cloudflared tunnel login` (browser opens, pick the domain)
4. `cloudflared tunnel create shortlist`
5. `cloudflared tunnel route dns shortlist jobs.yourdomain.com`
6. Run: `cloudflared tunnel run --url http://localhost:8765 shortlist`, with `jobagent serve --port 8765` running too.

To start it with Windows, write `%USERPROFILE%/.cloudflared/config.yml` and run `cloudflared service install`:

```yaml
tunnel: shortlist
credentials-file: C:/Users/<you>/.cloudflared/<tunnel-id>.json
ingress:
  - hostname: jobs.yourdomain.com
    service: http://localhost:8765
  - service: http_status:404
```

Extra lock (recommended): Cloudflare Zero Trust → Access → Applications → add `jobs.yourdomain.com`, allow only your email. Then it asks for an email code before the password.

"Apply now" from a phone still opens Chrome on the PC. Review and approve work from anywhere; applying needs you at the PC.

## Add a company

Add a line to `companies.yaml` with the name, the ATS (`greenhouse`, `lever`, `ashby`, `smartrecruiters` or `workable`) and the board slug from the careers URL. Then run `jobagent companies-check`.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

## Next phases

Tailored resume per job, a Telegram daily summary, a Gmail reply parser, and an EC2 deploy with Neon.
