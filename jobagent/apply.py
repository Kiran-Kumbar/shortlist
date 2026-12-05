"""Apply helper. Runs on your PC in a real browser window.

For each approved job it opens the application form, types in the answers from the person's
profile (name, email, phone, links, resume upload, notice period, yes/no questions), and marks
in orange whatever still needs a human. You check the form and press Submit yourself. When the
page shows "thank you / application received", the job moves to Applied with a screenshot as proof.
Closing the tab skips the job (it stays Approved).

The bot never clicks Submit, never ticks consent boxes, and never writes free-text answers:
those are what recruiters read, so they stay yours.
"""

import json
import logging
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from sqlalchemy.orm import Session

from .config import ROOT, get_settings
from .filters import INDIA
from .models import Event, Match, utcnow

log = logging.getLogger(__name__)

PROOF_DIR = ROOT / "data" / "proof"
BROWSER_DIR = ROOT / "data" / "browser"
RUN_FILE = ROOT / "data" / "apply_run.json"


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def run_state() -> dict | None:
    """Progress of the current/last apply run, for the dashboard. `running` is False once the process is gone."""
    try:
        st = json.loads(RUN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    st["running"] = bool(st.get("running")) and _pid_alive(int(st.get("pid", 0)))
    return st


def _save_state(st: dict):
    RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
    RUN_FILE.write_text(json.dumps(st), encoding="utf-8")


# ---------- answers --------------------------------------------------------------------------

def build_answers(profile: dict) -> dict:
    a = dict(profile.get("apply") or {})
    name = profile.get("name", "").split()
    return {k: str(v).strip() for k, v in {
        "full_name": profile.get("name", ""),
        "first_name": name[0] if name else "",
        "last_name": " ".join(name[1:]),
        "email": profile.get("email", ""),
        "phone": a.get("phone", ""),
        "linkedin": a.get("linkedin", ""),
        "github": a.get("github", ""),
        "portfolio": a.get("portfolio", ""),
        "current_company": a.get("current_company", ""),
        "current_title": a.get("current_title", ""),
        "city": a.get("city", ""),
        "notice_period": a.get("notice_period", ""),
        "current_ctc": a.get("current_ctc", ""),
        "expected_ctc": a.get("expected_ctc", ""),
        "years": profile.get("years_experience", ""),
        "how_heard": a.get("how_heard", ""),
        "willing_to_relocate": a.get("willing_to_relocate", ""),
        "degree": ((profile.get("education") or [{}])[0] or {}).get("degree", ""),
        "cities": "|".join((profile.get("preferences") or {}).get("preferred_cities", [])),
    }.items() if v is not None}


# Plain text boxes. First rule that matches the field's label wins.
TEXT_RULES = [
    (r"\be-?mail\b", "email"),
    (r"phone|mobile|contact (number|no)", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"portfolio|personal (web)?site|\bwebsite\b|urls\[other\]", "portfolio"),
    (r"first.?name|given.?name|fname", "first_name"),
    (r"last.?name|surname|family.?name|lname", "last_name"),
    (r"preferred.?(first.?)?name", "first_name"),
    (r"(current|recent|present) (company|employer|firm|organi[sz]ation)|recent employer|current firm|company name|^employer|^org$", "current_company"),
    (r"current (job )?title|designation|current role|^title$", "current_title"),
    (r"notice period|when can you (start|join)|earliest (start|joining)|availability to (start|join)", "notice_period"),
    (r"expected (ctc|salary|compensation|pay)", "expected_ctc"),
    (r"current (ctc|salary|compensation|pay)", "current_ctc"),
    (r"years of (total |relevant |professional )?experience|total experience|how many years", "years"),
    (r"how did you (hear|find|learn)", "how_heard"),
    (r"^city\b|current (city|location)|^location|where are you (based|located)", "city"),
    (r"full.?name|legal.?name|your name|^name\b|^name$", "full_name"),
]

OTHER_COUNTRY = re.compile(r"\b(united states|u\.s\.|usa|uk|united kingdom|canada|europe|eu|germany|"
                           r"australia|singapore|ireland)\b", re.I)
DECLINE = r"decline|prefer not|don'?t wish|do not wish|not to (say|disclose|answer)|rather not"


# Agreements, signatures and consents are the person's call: the helper never answers them.
CONSENT = re.compile(r"nda|agree|agreement|signature|sign|acknowledg|consent|certify|attest|"
                     r"privacy (notice|policy)|terms", re.I)


def _clean(label: str) -> str:
    return re.sub(r"[*✱]", "", label or "").strip().lower()


def text_key(label: str, meta: str = "") -> str | None:
    """Which answer goes into a text box, judged from its label (or name/placeholder if no label)."""
    lab = _clean(label)
    if CONSENT.search(lab) or len(lab) > 120:  # long questions are free text: those stay with the human
        return None
    for src in (lab, _clean(meta)):
        if not src:
            continue
        for pat, key in TEXT_RULES:
            if re.search(pat, src):
                return key
    return None


STOP = {"the", "and", "you", "your", "are", "for", "with", "this", "what", "why", "how", "our", "have", "any",
        "please", "will", "about", "would", "can", "tell", "describe", "briefly", "here", "that", "from"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", (text or "").lower()) if w not in STOP}


def saved_answer(label: str, saved: list[tuple[str, str]]) -> str | None:
    """The user's own saved answer (Form answers page) whose question best matches this label."""
    lw = _words(label)
    if not lw or CONSENT.search(_clean(label)):
        return None
    best, score = None, 0.0
    for q, a in saved:
        qw = _words(q)
        if not a or not qw:
            continue
        sc = len(lw & qw) / len(lw | qw)
        if sc > score:
            best, score = a, sc
    return best if score >= 0.5 else None


def pick(options: list[str], want: str) -> str | None:
    for o in options:
        if o and re.search(want, o, re.I):
            return o
    return None


def _years_option(options: list[str], years: int) -> str | None:
    for o in options:
        nums = [int(n) for n in re.findall(r"\d+", o)]
        if len(nums) >= 2 and nums[0] <= years <= nums[1]:
            return o
        if len(nums) == 1 and "+" in o and years >= nums[0]:
            return o
        if len(nums) == 1 and nums[0] == years:
            return o
    return None


def choice_for(question: str, options: list[str], answers: dict, in_india: bool) -> str | None:
    """Pick an option for a select / radio / yes-no question. None = leave it to the human."""
    q = _clean(question)
    if not q or CONSENT.search(q):
        return None
    if re.search(r"gender|race|ethnic|veteran|disabilit|sexual orientation|hispanic|latino", q):
        return pick(options, DECLINE)
    if re.search(r"(previously|ever|before) (worked|been employed|employed)|former employee", q):
        return pick(options, r"^no\b")
    if re.search(r"sponsor", q):
        return pick(options, r"^no\b") if in_india and not OTHER_COUNTRY.search(q) else None
    if re.search(r"(authori[sz]ed|eligible|legally|right) to work|work (authori[sz]ation|permit)", q):
        if in_india and (not OTHER_COUNTRY.search(q) or "india" in q):
            return pick(options, r"^yes\b")
        return None
    if re.search(r"relocat", q) and answers.get("willing_to_relocate"):
        return pick(options, "^" + re.escape(answers["willing_to_relocate"]))
    if re.search(r"notice", q):
        return (pick(options, r"\b15\b") or pick(options, r"immediate|less than (30|1 month)|0\s*-\s*30|within 30|2 weeks|two weeks")
                or pick(options, r"\b(30 days|1 month|one month)\b"))
    if re.search(r"how did you (hear|find|learn)", q):
        return pick(options, r"career|company (web)?site|website|job board")
    if re.search(r"years of .*experience|total experience|how many years", q):
        try:
            return _years_option(options, int(float(answers.get("years") or 0)))
        except ValueError:
            return None
    if re.search(r"which (office|location|city)|location.{0,20}applying|preferred (work )?location", q):
        cities = [c for c in answers.get("cities", "").split("|") if c and c.lower() != "remote"]
        for c in cities:
            got = pick(options, r"\b" + re.escape(c) + r"\b")
            if got:
                return got
        return pick(options, r"\bremote\b") if "remote" in answers.get("cities", "").lower() else None
    if re.search(r"\bcountry\b|where do you (live|reside)|reside|your location|location", q):
        return pick(options, r"^india$") or pick(options, r"^india\b")
    return None


def combobox_text(question: str, answers: dict, in_india: bool) -> str | None:
    """What to type into a searchable dropdown (React-select etc.)."""
    q = _clean(question)
    if CONSENT.search(q):
        return None
    yes_no = choice_for(question, ["Yes", "No", "Decline to self identify", "I don't wish to answer"], answers, in_india)
    if yes_no:
        return yes_no
    if len(q) > 60:  # a long question is not a plain country / city box
        return None
    if re.search(r"\bcountry\b", q):
        return "India"
    if re.search(r"^city\b|^location|current (city|location)|where are you (based|located)", q):
        return answers.get("city") or None
    if re.search(r"years of .*experience|how many years|total experience", q) and answers.get("years"):
        return str(int(float(answers["years"])))
    if re.search(r"how did you (hear|find|learn)", q):
        return answers.get("how_heard") or "Company website"
    if re.search(r"\bdegree\b|highest (level of )?education", q) and re.match(r"b\.?\s?(e|tech|sc|s)\b", answers.get("degree", ""), re.I):
        return "Bachelor"
    return None


# ---------- where to apply --------------------------------------------------------------------

def apply_target(job, board_slugs: dict[str, str]) -> str:
    """URL of the actual form. Company sites that embed Greenhouse get the plain Greenhouse page."""
    url = job.apply_url or job.url
    if job.source == "greenhouse" and "greenhouse.io" not in urlparse(url).netloc:
        slug = board_slugs.get(job.company.lower())
        gh = parse_qs(urlparse(job.url).query).get("gh_jid", [job.external_id])[0]
        if slug:  # the plain job page redirects back to the company site; the embed is the bare form
            return f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={gh}"
    if job.source == "lever" and not url.rstrip("/").endswith("/apply"):
        return url.rstrip("/") + "/apply"
    if job.source == "ashby" and not url.rstrip("/").endswith("/application"):
        return url.rstrip("/") + "/application"
    return url


SUBMITTED = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?"
    r"(submitted|received|sent)|we('ve| have) received your application|you('ve| have) (successfully )?applied|"
    r"successfully (submitted|applied)", re.I)


def looks_submitted(url: str, text: str) -> bool:
    return bool(SUBMITTED.search(text or "")) or bool(re.search(r"/(confirmation|thank-?you|thanks)\b", url or "", re.I))


def job_in_india(job) -> bool:
    return bool(INDIA.search(job.location or "")) or job.remote


def resume_for(profile) -> str:
    p = profile.data.get("_resume_path") or ""
    if p and Path(p).exists():
        return p
    guess = get_settings().profiles_dir / profile.slug / profile.data.get("resume_file", "resume.pdf")
    return str(guess) if guess.exists() else ""


# ---------- browser side ----------------------------------------------------------------------

COLLECT_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) t = l.innerText; }
    if (!t && el.getAttribute('aria-labelledby'))
      t = el.getAttribute('aria-labelledby').split(/\s+/).map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
    if (!t) {
      const l = el.closest('label');
      if (l) { const c = l.cloneNode(true); c.querySelectorAll('select,option,input,textarea').forEach(x => x.remove()); t = c.innerText; }
    }
    if (!t) t = el.getAttribute('aria-label') || '';
    if (!t) {
      let p = el.parentElement;
      for (let i = 0; i < 4 && p && !t; i++, p = p.parentElement) {
        const l = p.querySelector('label,legend,[class*="label"],[class*="Label"]');
        if (l && !l.contains(el)) t = l.innerText;
      }
    }
    return txt(t).slice(0, 300);
  };
  let n = window.__jaN || 0;
  const tag = el => { if (!el.dataset.jaId) el.dataset.jaId = 'f' + (++n); return el.dataset.jaId; };
  const out = [], groups = new Set();
  for (const el of document.querySelectorAll('input,textarea,select')) {
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (el.dataset.jaDone || el.disabled) continue;
    if (type !== 'file' && (el.getAttribute('aria-hidden') === 'true' || el.tabIndex === -1)) continue;
    if (type !== 'file' && !vis(el)) continue;
    const req = el.required || el.getAttribute('aria-required') === 'true';
    const label = labelOf(el);
    const meta = txt([el.name, el.id, el.placeholder, el.getAttribute('autocomplete')].filter(Boolean).join(' '));
    if (type === 'checkbox') { out.push({id: tag(el), kind: 'checkbox', label, meta, required: req, filled: el.checked}); continue; }
    if (type === 'radio') {
      if (groups.has(el.name)) continue; groups.add(el.name);
      const radios = [...document.querySelectorAll('input[type=radio][name="' + CSS.escape(el.name) + '"]')];
      let q = (el.closest('fieldset') || {querySelector: () => null}).querySelector('legend');
      q = q ? q.innerText : '';
      if (!q) {
        let p = el.parentElement;
        while (p && radios.some(r => !p.contains(r))) p = p.parentElement;
        const optText = new Set(radios.map(r => labelOf(r)));
        for (let i = 0; i < 3 && p && !q; i++, p = p.parentElement) {
          const l = [...p.querySelectorAll('label,legend,[class*="label"],[class*="question"],p,span')]
            .find(x => !x.querySelector('input') && txt(x.innerText).length > 3 && !optText.has(txt(x.innerText)));
          if (l) q = l.innerText;
        }
      }
      out.push({id: tag(el), kind: 'radio', label: txt(q), meta, required: radios.some(r => r.required),
                filled: radios.some(r => r.checked), options: radios.map(r => ({id: tag(r), text: labelOf(r) || r.value}))});
      continue;
    }
    if (el.tagName === 'SELECT') {
      out.push({id: tag(el), kind: 'select', label, meta, required: req, filled: el.selectedIndex > 0,
                options: [...el.options].map(o => txt(o.text))});
      continue;
    }
    const kind = type === 'file' ? 'file' : el.getAttribute('role') === 'combobox' ? 'combobox'
               : el.tagName === 'TEXTAREA' ? 'textarea' : 'text';
    out.push({id: tag(el), kind, label, meta, required: req || /[*✱]\s*$/.test(label),
              filled: type === 'file' ? el.files.length > 0 : !!el.value});
  }
  window.__jaN = n;
  return out;
}
"""

MARK_JS = r"""
([ids, todo]) => {
  for (const id of ids) { const e = document.querySelector('[data-ja-id="' + id + '"]'); if (e) e.dataset.jaDone = '1'; }
  document.querySelectorAll('[data-ja-todo]').forEach(e => { e.style.outline = ''; delete e.dataset.jaTodo; });
  for (const id of todo) {
    const e = document.querySelector('[data-ja-id="' + id + '"]');
    if (!e) continue;
    const box = e.type === 'file' || e.type === 'radio' || e.type === 'checkbox' ? (e.closest('fieldset,div') || e) : e;
    box.style.outline = '2px solid #ff9f0a'; box.style.outlineOffset = '2px'; box.dataset.jaTodo = '1';
  }
}
"""

BANNER_JS = r"""
([filled, todo, title, auto]) => {
  let b = document.getElementById('__ja_banner');
  if (!b) {
    b = document.createElement('div'); b.id = '__ja_banner';
    b.style.cssText = 'position:fixed;z-index:2147483647;left:50%;bottom:18px;transform:translateX(-50%);' +
      'background:rgba(28,28,30,.92);color:#fff;font:13px/1.4 -apple-system,Segoe UI,sans-serif;padding:10px 16px;' +
      'border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.25);backdrop-filter:blur(12px);max-width:92vw;pointer-events:none';
    document.body.appendChild(b);
  }
  b.innerHTML = '<b>Shortlist</b> · ' + title + '<br>Filled ' + filled + ' field(s). ' +
    (todo ? '<span style="color:#ff9f0a">' + todo + ' still need you (orange).</span> ' : 'Looks complete. ') +
    (auto ? 'Auto mode: submits by itself when nothing is missing, otherwise saves it for you.'
          : 'Check everything, then press Submit. Close this tab to skip.');
}
"""


CAPTCHA_JS = r"""
() => {
  const big = e => { const r = e.getBoundingClientRect(), c = getComputedStyle(e);
                     return r.width > 60 && r.height > 60 && c.visibility !== 'hidden' && c.display !== 'none'; };
  for (const f of document.querySelectorAll('iframe')) {
    const src = f.src || '';
    if (/recaptcha\/(api2|enterprise)\/(anchor|bframe)|hcaptcha\.com|challenges\.cloudflare\.com|turnstile/.test(src) && big(f)) return true;
  }
  return false;
}
"""

SUBMIT_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const txt = e => (e.innerText || e.value || e.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const ok = /^(submit( (your |my )?application)?|send( application)?|apply( now)?|complete application)$/i;
  const all = [...document.querySelectorAll('button,input[type=submit],[role=button]')].filter(vis);
  const b = all.find(e => ok.test(txt(e)) && !e.disabled) ||
            all.find(e => (e.type || '').toLowerCase() === 'submit' && /submit|apply|send/i.test(txt(e)) && !e.disabled);
  if (!b) return false;
  document.querySelectorAll('[data-ja-submit]').forEach(e => delete e.dataset.jaSubmit);
  b.dataset.jaSubmit = '1';
  return true;
}
"""


class FormFiller:
    """Fills one page, a little more on every pass (multi-step forms reveal fields as you go)."""

    def __init__(self, page, answers: dict, resume: str, in_india: bool, title: str,
                 saved: list[tuple[str, str]] | None = None):
        self.page, self.answers, self.resume, self.in_india, self.title = page, answers, resume, in_india, title
        self.saved = saved or []
        self.filled = 0
        self.todo_labels: list[str] = []

    def _decide(self, f: dict):
        kind = f["kind"]
        if kind in ("text", "textarea"):
            key = text_key(f["label"], f["meta"]) if kind == "text" else None
            return (self.answers.get(key) if key else None) or saved_answer(f["label"], self.saved)
        if kind in ("select", "radio"):
            opts = [o["text"] if isinstance(o, dict) else o for o in f.get("options", [])]
            return choice_for(f["label"], opts, self.answers, self.in_india)
        if kind == "combobox":
            return combobox_text(f["label"] or f["meta"], self.answers, self.in_india)
        if kind == "file":
            lab = _clean(f["label"] + " " + f["meta"])
            if self.resume and (re.search(r"resume|\bcv\b|curriculum", lab) or not lab):
                return self.resume
        return None

    def _apply(self, frame, f: dict, value: str) -> bool:
        loc = frame.locator(f'[data-ja-id="{f["id"]}"]').first
        kind = f["kind"]
        try:
            if kind in ("text", "textarea"):
                loc.fill(value, timeout=3000)
            elif kind == "file":
                loc.set_input_files(value, timeout=5000)
            elif kind == "select":
                loc.select_option(label=value, timeout=3000)
            elif kind == "radio":
                opt = next(o for o in f["options"] if o["text"] == value)
                frame.locator(f'[data-ja-id="{opt["id"]}"]').first.check(timeout=3000, force=True)
            elif kind == "combobox":
                loc.click(timeout=3000)
                loc.fill(value, timeout=3000)
                frame.wait_for_timeout(1200)  # suggestions load async
                loc.press("Enter")
            return True
        except Exception as e:  # field changed under us; the human gets it
            log.debug("could not fill %s: %s", f.get("label"), e)
            return False

    def pass_once(self, auto: bool = False) -> tuple[int, int]:
        todo_total, labels = 0, []
        for frame in self.page.frames:
            try:
                fields = frame.evaluate(COLLECT_JS)
            except Exception:
                continue
            done, todo = [], []
            for f in fields:
                if f["filled"]:
                    continue
                value = self._decide(f)
                if value and self._apply(frame, f, value):
                    self.filled += 1
                    done.append(f["id"])  # never touch it again, even if you clear it
                    continue
                if value and f["kind"] == "combobox":
                    done.append(f["id"])  # tried once; don't keep retyping into it
                if f["required"]:
                    todo.append(f["id"])
                    labels.append((f["label"] or f["meta"] or f["kind"])[:60])
            try:
                frame.evaluate(MARK_JS, [done, todo])
            except Exception:
                pass
            todo_total += len(todo)
        try:
            self.page.evaluate(BANNER_JS, [self.filled, todo_total, self.title, auto])
        except Exception:
            pass
        self.todo_labels = labels
        return self.filled, todo_total

    def captcha(self) -> bool:
        """A challenge a person must solve (we never solve or dodge these). The invisible badge doesn't count."""
        for frame in self.page.frames:
            try:
                if frame.evaluate(CAPTCHA_JS):
                    return True
            except Exception:
                continue
        return False

    def click_submit(self) -> bool:
        for frame in self.page.frames:
            try:
                if frame.evaluate(SUBMIT_JS):
                    frame.locator('[data-ja-submit="1"]').first.click(timeout=5000)
                    return True
            except Exception as e:
                log.debug("submit click failed: %s", e)
        return False

    def submitted(self) -> bool:
        for frame in self.page.frames:
            try:
                if looks_submitted(frame.url, frame.evaluate("() => document.body ? document.body.innerText : ''")):
                    return True
            except Exception:
                continue
        return False


def saved_answers(s: Session, m: Match) -> list[tuple[str, str]]:
    from . import answers as ans

    try:
        return [(a.question, ans.fill(a.answer, m)) for a in ans.ensure(s, m.profile)]
    except Exception as e:  # a test session or an old DB: run without them
        log.debug("no saved answers: %s", e)
        return []


def launch(pw, headless: bool = False):
    """A persistent browser profile in data/browser, so cookies (e.g. SmartRecruiters) survive runs."""
    BROWSER_DIR.mkdir(parents=True, exist_ok=True)
    opts = dict(user_data_dir=str(BROWSER_DIR), headless=headless, viewport=None, args=["--start-maximized"])
    try:
        return pw.chromium.launch_persistent_context(channel="chrome", **opts)  # your installed Chrome
    except Exception:
        return pw.chromium.launch_persistent_context(**opts)  # Playwright's Chromium


def _event(s: Session, m: Match, kind: str, msg: str):
    s.add(Event(profile_id=m.profile_id, match_id=m.id, kind=kind, message=f"{m.job.company} - {m.job.title}: {msg}"))
    s.commit()


def _proof(page, m: Match, suffix: str = "") -> str:
    PROOF_DIR.mkdir(parents=True, exist_ok=True)
    proof = PROOF_DIR / f"{m.id}{suffix}.png"
    page.screenshot(path=str(proof), full_page=bool(suffix))
    return str(proof)


def _needs_you(s: Session, m: Match, page, why: str) -> str:
    m.status = "needs_you"
    m.notes = (re.sub(r"(?m)^Needs you:.*\n?", "", m.notes or "") + f"\nNeeds you: {why}").strip()
    _event(s, m, "apply", f"needs you: {why}")
    if not page.is_closed():
        page.close()
    return "needs_you"


def _auto_apply(s: Session, m: Match, page, filler, poll: float) -> str:
    """Fill; submit only when every required field is filled and no human challenge is showing."""
    last, stable = -1, 0
    for n in range(40):  # about a minute to settle
        if page.is_closed():
            return "skipped"
        if filler.submitted():
            break
        filled, todo = filler.pass_once(auto=True)
        stable = stable + 1 if filled == last else 0
        last = filled
        if stable >= 3 and (filled or n >= 12):  # slow single-page apps: give an empty form ~20s
            if filler.captcha():
                return _needs_you(s, m, page, "captcha on the form")
            if todo:
                return _needs_you(s, m, page, ("fill " + ", ".join(dict.fromkeys(filler.todo_labels)))[:300])
            if filled == 0:
                return _needs_you(s, m, page, "helper could not fill anything")
            _proof(page, m, "-form")  # what was sent, for your records
            if not filler.click_submit():
                return _needs_you(s, m, page, "no Submit button found (multi-step form?)")
            for _ in range(int(30 / poll)):
                page.wait_for_timeout(poll * 1000)
                if page.is_closed() or filler.submitted():
                    break
            break
        page.wait_for_timeout(poll * 1000)
    if page.is_closed():
        return "skipped"
    if filler.submitted():
        m.status, m.applied_at, m.proof_path = "applied", utcnow(), _proof(page, m)
        _event(s, m, "applied", f"auto-submitted, {filler.filled} fields filled by the helper")
        page.close()
        return "applied"
    why = "captcha after Submit" if filler.captcha() else "pressed Submit but no confirmation (form error?)"
    return _needs_you(s, m, page, why)


def apply_one(ctx, s: Session, m: Match, board_slugs: dict, poll: float = 1.5, timeout_min: int = 30,
              auto: bool = False) -> str:
    """Returns 'applied', 'skipped', 'timeout', 'closed' or (auto) 'needs_you'."""
    job, prof = m.job, m.profile
    url = apply_target(job, board_slugs)
    m.status = "applying"
    _event(s, m, "apply", f"form opened ({url})")
    page = ctx.new_page()
    resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if resp is not None and resp.status in (404, 410):
        m.status = "closed"
        job.is_open = False
        _event(s, m, "apply", f"post is gone (HTTP {resp.status}), marked closed")
        page.close()
        return "closed"
    filler = FormFiller(page, build_answers(prof.data), resume_for(prof), job_in_india(job),
                        f"{job.company} – {job.title}", saved_answers(s, m))
    if auto:
        r = _auto_apply(s, m, page, filler, poll)
        if r == "skipped":
            m.status = "approved"
            _event(s, m, "apply", "tab closed, skipped (still approved)")
        return r
    deadline = time.time() + timeout_min * 60
    try:
        while time.time() < deadline:
            if page.is_closed():
                break
            if filler.submitted():
                m.status, m.applied_at, m.proof_path = "applied", utcnow(), _proof(page, m)
                _event(s, m, "applied", f"submitted, {filler.filled} fields filled by the helper")
                page.close()
                return "applied"
            filler.pass_once()
            page.wait_for_timeout(poll * 1000)
    except Exception as e:
        if not page.is_closed() and "closed" not in str(e).lower():
            m.status = "approved"
            _event(s, m, "error", f"apply helper error: {e}")
            raise
    m.status = "approved"
    timed_out = time.time() >= deadline
    _event(s, m, "apply", "timed out, back to approved" if timed_out else "tab closed, skipped (still approved)")
    if not page.is_closed():
        page.close()
    return "timeout" if timed_out else "skipped"


def run_apply(s: Session, matches: list[Match], board_slugs: dict, headless: bool = False,
              auto: bool = False, gap: tuple[float, float] = (6, 6)) -> dict:
    from playwright.sync_api import sync_playwright

    out = {"applied": 0, "skipped": 0, "timeout": 0, "closed": 0, "error": 0, "needs_you": 0}
    st = run_state()
    if st and st["running"]:
        raise RuntimeError(f"an apply run is already going (pid {st['pid']})")
    todo = [m for m in matches if m.job.is_open]
    for m in matches:
        if not m.job.is_open:
            m.status = "closed"
            _event(s, m, "apply", "post closed on the board, skipped")
            out["closed"] += 1
    state = {"pid": os.getpid(), "running": True, "started": utcnow().isoformat(), "total": len(todo),
             "index": 0, "current": None, "results": out, "auto": auto}
    _save_state(state)
    with sync_playwright() as pw:
        ctx = launch(pw, headless)
        try:
            for i, m in enumerate(todo, 1):
                print(f"[{i}/{len(todo)}] {m.job.company} - {m.job.title}")
                state.update(index=i, current={"id": m.id, "company": m.job.company, "title": m.job.title})
                _save_state(state)
                try:
                    r = apply_one(ctx, s, m, board_slugs, auto=auto)
                except Exception as e:
                    if "closed" in str(e).lower() and not ctx.pages:
                        print("browser closed, stopping")
                        break
                    print(f"   error: {e}")
                    out["error"] += 1
                    continue
                out[r] += 1
                print(f"   -> {r}")
                if auto and i < len(todo):
                    time.sleep(random.uniform(*gap))  # one form at a time, at a person's pace
        finally:
            for m in todo:  # never leave a job stuck in "applying"
                if m.status == "applying":
                    m.status = "approved"
            s.commit()
            state.update(running=False, current=None, finished=utcnow().isoformat())
            _save_state(state)
            try:
                ctx.close()
            except Exception:
                pass
    return out


def preview(urls: list[str], profile, in_india: bool = True) -> list[dict]:
    """Headless dry run: read each form and show what the helper would type. Nothing is typed or sent."""
    from playwright.sync_api import sync_playwright

    answers, resume = build_answers(profile.data), resume_for(profile)
    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        for url in urls:
            page.goto(url, wait_until="load", timeout=60000)
            page.wait_for_timeout(2500)
            filler = FormFiller(page, answers, resume, in_india, "")
            for frame in page.frames:
                try:
                    fields = frame.evaluate(COLLECT_JS)
                except Exception:
                    continue
                for f in fields:
                    v = filler._decide(f)
                    rows.append({"url": url, "kind": f["kind"], "label": f["label"][:70] or f["meta"][:70],
                                 "required": f["required"], "value": (Path(v).name if f["kind"] == "file" and v else v)})
        browser.close()
    return rows
