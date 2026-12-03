"""People. Each person is one folder: profiles/<slug>/profile.yaml (+ optional resume.pdf).

Adding a second person = copy profiles/example, edit the YAML, run `jobagent profiles`.
"""

from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Event, Profile

REQUIRED = ["name", "headline", "years_experience", "skills", "preferences"]


class ProfileError(ValueError):
    pass


def validate(data: dict, where: str) -> None:
    missing = [k for k in REQUIRED if k not in data]
    if missing:
        raise ProfileError(f"{where}: missing keys {missing}")
    prefs = data["preferences"]
    if not isinstance(prefs, dict):
        raise ProfileError(f"{where}: preferences must be a mapping")
    if not isinstance(data["skills"], (dict, list)):
        raise ProfileError(f"{where}: skills must be a mapping or list")


def read_profile(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    validate(data, str(path))
    resume = path.parent / data.get("resume_file", "resume.pdf")
    data["_resume_path"] = str(resume) if resume.exists() else ""
    return data


def sync_profiles(s: Session, profiles_dir: Path) -> list[Profile]:
    """Upsert every profiles/*/profile.yaml into the DB. `example` (the template) and folders starting
    with '_' are skipped, so only real people ever show up."""
    out = []
    for f in sorted(profiles_dir.glob("*/profile.yaml")):
        slug = f.parent.name
        if slug.startswith("_") or slug == "example":
            continue
        data = read_profile(f)
        p = s.scalar(select(Profile).where(Profile.slug == slug))
        if p is None:
            p = Profile(slug=slug, name=data["name"], data=data, active=data.get("active", True))
            s.add(p)
            s.flush()
            s.add(Event(profile_id=p.id, kind="profile", message=f"profile '{slug}' added"))
        else:
            p.name, p.data, p.active = data["name"], data, data.get("active", True)
        out.append(p)
    s.commit()
    return out


def active_profiles(s: Session, slug: str | None = None) -> list[Profile]:
    q = select(Profile).where(Profile.active.is_(True))
    if slug:
        q = q.where(Profile.slug == slug)
    return list(s.scalars(q.order_by(Profile.id)))
