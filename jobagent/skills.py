"""Tech vocabulary used to find skills in job posts. canonical name -> regex alternatives."""

import re

VOCAB: dict[str, list[str]] = {
    # languages
    "python": [r"python"], "javascript": [r"javascript", r"\bjs\b"], "typescript": [r"typescript", r"\bts\b"],
    "java": [r"\bjava\b(?!\s*script)"], "go": [r"\bgolang\b", r"\bgo\b(?= (?:lang|developer|engineer|services))"],
    "rust": [r"\brust\b"], "c++": [r"c\+\+"], "c#": [r"c#", r"\.net\b"], "kotlin": [r"kotlin"],
    "swift": [r"\bswift\b"], "ruby": [r"\bruby\b", r"rails"], "php": [r"\bphp\b", r"laravel"],
    "scala": [r"\bscala\b"], "sql": [r"\bsql\b"], "bash": [r"\bbash\b", r"shell scripting"],
    # frontend
    "react": [r"\breact(?:\.js|js)?\b(?! native)"], "next.js": [r"next\.?js", r"\bnextjs\b"],
    "vue": [r"\bvue"], "angular": [r"angular"], "html/css": [r"\bhtml\b", r"\bcss\b"],
    "tailwind": [r"tailwind"], "redux": [r"redux"], "react native": [r"react native"],
    # backend
    "node.js": [r"node\.?js", r"\bnode\b"], "nestjs": [r"nest\.?js"], "express": [r"express(?:\.js|js)?\b"],
    "fastapi": [r"fastapi"], "django": [r"django"], "flask": [r"flask"], "spring": [r"spring boot", r"\bspring\b"],
    "graphql": [r"graphql"], "rest api": [r"\brest(?:ful)?\b", r"rest api"], "grpc": [r"grpc"],
    "websockets": [r"websocket", r"socket\.io"], "microservices": [r"microservice"],
    "kafka": [r"kafka"], "rabbitmq": [r"rabbitmq"], "bullmq": [r"bullmq"],
    # data
    "postgresql": [r"postgres"], "mysql": [r"mysql"], "mongodb": [r"mongo"], "redis": [r"redis"],
    "elasticsearch": [r"elasticsearch", r"opensearch"], "dynamodb": [r"dynamodb"], "prisma": [r"prisma"],
    "spark": [r"\bspark\b"], "airflow": [r"airflow"], "snowflake": [r"snowflake"], "bigquery": [r"bigquery"],
    # cloud / devops
    "aws": [r"\baws\b", r"amazon web services", r"\bec2\b", r"\bs3\b", r"lambda"], "gcp": [r"\bgcp\b", r"google cloud"],
    "azure": [r"azure"], "docker": [r"docker", r"container"], "kubernetes": [r"kubernetes", r"\bk8s\b"],
    "terraform": [r"terraform"], "ci/cd": [r"ci/cd", r"\bci\b", r"github actions", r"jenkins", r"pipelines?"],
    "linux": [r"linux", r"ubuntu", r"unix"], "nginx": [r"nginx"], "monitoring": [r"prometheus", r"grafana", r"datadog", r"sentry", r"observability"],
    # ai
    "llm": [r"\bllms?\b", r"large language model", r"gpt", r"claude", r"llama", r"gemini", r"generative ai", r"genai", r"gen ai"],
    "rag": [r"\brag\b", r"retrieval[- ]augmented"], "ai agents": [r"\bagents?\b", r"agentic", r"tool[- ]calling", r"function calling"],
    "vector db": [r"vector (?:db|database|search|store)", r"pgvector", r"pinecone", r"weaviate", r"qdrant", r"embeddings?"],
    "langchain": [r"langchain", r"langgraph", r"llamaindex"], "machine learning": [r"machine learning", r"\bml\b"],
    "pytorch": [r"pytorch"], "tensorflow": [r"tensorflow"], "nlp": [r"\bnlp\b", r"natural language"],
    "hugging face": [r"hugging ?face", r"transformers"],
    # testing / misc
    "testing": [r"unit test", r"\bjest\b", r"pytest", r"playwright", r"cypress", r"vitest", r"test automation", r"tdd"],
    "git": [r"\bgit\b", r"github", r"gitlab", r"bitbucket"], "oauth": [r"oauth", r"\bjwt\b", r"\bsso\b"],
    "payments": [r"payment", r"razorpay", r"stripe"], "system design": [r"system design", r"distributed systems?", r"scalab"],
}

_COMPILED = {k: re.compile("|".join(v), re.I) for k, v in VOCAB.items()}


def find_skills(text: str) -> set[str]:
    return {k for k, rx in _COMPILED.items() if rx.search(text or "")}


def normalize(skills: list[str]) -> set[str]:
    """Map a person's free-text skills onto the vocabulary (so 'NestJS' and 'nestjs' both count)."""
    out = set()
    for s in skills:
        hits = find_skills(s)
        out |= hits if hits else {s.lower()}
    return out
