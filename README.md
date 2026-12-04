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
| `jobagent outreach [-p slug] [--drafts-only]` | HR emails: mark replies, draft for good jobs with a published address, send up to the daily limit |
| `jobagent daily [-p slug]` | run + outreach (what the Windows scheduled task calls) |
| `jobagent serve [--host] [--port 8000]` | dashboard at http://127.0.0.1:8000 |

## How a job gets scored

1. **Prefilter:** title and location only (India cities, or global remote).
2. **Hard checks:** freshness (`max_job_age_days`), asked years ≤ your years + `max_years_gap`, scam wording, senior or excluded titles.
3. **Rule score (0-100):** 50% skills (how many of your skills the post names), 20% title, 20% experience, 10% location. A job needs at least `min_rule_score`.
4. **AI score:** Groq reads the full post and your profile and returns a score, a verdict, reasons and red flags. A "skip" verdict with red flags is moved to rejected, and the reason goes in its notes.

## Applying (you, on the company site)

No browser automation: company sites flag a remote-controlled Chrome, so you apply in your own browser.

1. Open a job on the dashboard (phone or PC). It shows the score, why it fits, the full description and **Open job post**.
2. **Your details** lists every common form answer from `profile.yaml` (name, email, phone, city, years, current company, notice period, links, education, skills, a short intro), each with a **Copy** button, plus **Resume PDF** to download. Fields the profile leaves empty (CTC, LinkedIn…) are listed so you answer them yourself.
3. Tap **I applied** when done.

## HR emails

`jobagent outreach` (also part of `jobagent daily`):

1. Marks sent emails as **replied** or **bounced** by reading the Gmail inbox.
2. For every open job scoring `EMAIL_MIN_SCORE`+ that has an application address, writes a short draft: the role, why you fit (your headline, years, current company, matched skills, two most relevant projects), notice period, the job link, resume attached. Addresses come from the job post, from an `email:` you add to a company in `companies.yaml`, or from one you type on the job page.
3. Sends drafts, best jobs first, up to `EMAIL_DAILY_LIMIT` per 24 hours, from `GMAIL_USER` (defaults to the profile email) with the resume attached.

Accommodation, privacy, no-reply and similar contacts in a post are ignored. An address is never mailed twice, and there are no follow-ups. Without `GMAIL_APP_PASSWORD` in `.env` nothing is sent; everything stays a draft on the **Emails** page, where you can edit, send or skip each one. Create the App password at https://myaccount.google.com/apppasswords (needs 2-step verification).

## Dashboard

Called **Shortlist**. Pages: Jobs (To review / Saved / Applied / Rejected), Emails, Activity, How it works. Switch person with the dropdown (`?p=slug`). The job page has the full post, the reasons, your copy-ready details, the HR email, the status and your notes. `/health` gives the time of the last run.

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

## Add a company

Add a line to `companies.yaml` with the name, the ATS (`greenhouse`, `lever`, `ashby`, `smartrecruiters` or `workable`) and the board slug from the careers URL. Then run `jobagent companies-check`.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

## Next phases

Tailored resume per job, a Telegram daily summary, a Gmail reply parser, and an EC2 deploy with Neon.
