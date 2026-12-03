import pytest
from sqlalchemy.orm import sessionmaker

from jobagent.db import init_db, make_engine

PROFILE = {
    "name": "Test Person",
    "headline": "Full-Stack Engineer",
    "years_experience": 2,
    "location": "Belagavi, India",
    "preferences": {
        "titles_include": ["software engineer", "full stack", "backend", "ai engineer", "developer"],
        "titles_strong": ["full stack", "ai engineer"],
        "preferred_cities": ["Bengaluru", "Remote"],
        "max_years_gap": 2,
        "max_job_age_days": 90,
        "min_rule_score": 40,
    },
    "skills": {"backend": ["Node.js", "NestJS", "Python", "FastAPI", "PostgreSQL", "Redis", "Docker", "AWS"],
               "frontend": ["React", "Next.js", "TypeScript"], "ai": ["LLM", "RAG"]},
    "projects": [{"name": "Shop", "stack": ["NestJS", "MongoDB"], "bullets": ["Built an e-commerce backend."]}],
}


@pytest.fixture
def profile_data():
    import copy
    return copy.deepcopy(PROFILE)


@pytest.fixture
def session():
    engine = make_engine("sqlite://")
    init_db(engine)
    s = sessionmaker(engine, expire_on_commit=False)()
    yield s
    s.close()
