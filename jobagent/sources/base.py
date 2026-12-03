"""Shared types and helpers for job sources."""

import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import httpx

USER_AGENT = "job-agent/0.1 (personal job search tool)"


@dataclass
class Company:
    name: str
    ats: str
    slug: str


@dataclass
class RawJob:
    source: str
    external_id: str
    company: str
    title: str
    url: str
    location: str = ""
    remote: bool = False
    department: str = ""
    employment_type: str = ""
    salary: str = ""
    apply_url: str = ""
    description: str = ""
    posted_at: datetime | None = None
    extra: dict = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.company, self.title, self.location)


# A source fetches every open job of one company. `keep` lets sources whose list
# endpoint has no description fetch details only for jobs worth keeping.
Keep = Callable[[RawJob], bool]


def fingerprint(company: str, title: str, location: str) -> str:
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    city = norm(location).split(" ")[0] if location else ""
    return hashlib.sha1(f"{norm(company)}|{norm(title)}|{city}".encode()).hexdigest()[:20]


_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr)[^>]*>", re.I)


def html_to_text(raw: str | None) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)          # Greenhouse double-escapes its HTML
    text = _BLOCK.sub("\n", text)
    text = _TAG.sub("", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def parse_dt(value) -> datetime | None:
    """Accepts ISO strings or epoch milliseconds; returns naive UTC."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        else:
            s = str(value).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OSError, OverflowError):
        return None


def get_json(client: httpx.Client, url: str, **kw):
    r = client.get(url, **kw)
    r.raise_for_status()
    return r.json()


def make_client(timeout: float = 25.0) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=True,
                        headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
