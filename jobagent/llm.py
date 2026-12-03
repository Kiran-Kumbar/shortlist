"""Tiny LLM client. Groq speaks the OpenAI chat API, so swapping providers is one URL + key."""

import json
import time

import httpx

from .config import get_settings

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, api_key: str, model: str, url: str = GROQ_URL, min_interval: float = 2.2):
        self.api_key, self.model, self.url = api_key, model, url
        self.min_interval = min_interval  # stay under free-tier requests/minute
        self._last = 0.0
        self.client = httpx.Client(timeout=60)

    def json_chat(self, system: str, user: str, max_tokens: int = 700, retries: int = 4) -> dict:
        body = {
            "model": self.model,
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        for attempt in range(retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.post(self.url, json=body, headers={"Authorization": f"Bearer {self.api_key}"})
            except httpx.HTTPError as e:
                if attempt == retries - 1:
                    raise LLMError(str(e)) from e
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = float(r.headers.get("retry-after", 0) or 0)
                time.sleep(max(retry_after, 5 * (attempt + 1)))
                continue
            if r.status_code != 200:
                raise LLMError(f"{r.status_code}: {r.text[:300]}")
            content = r.json()["choices"][0]["message"]["content"]
            try:
                return json.loads(content)
            except json.JSONDecodeError as e:
                raise LLMError(f"bad JSON from model: {content[:200]}") from e
        raise LLMError("rate limited, gave up after retries")


def get_llm() -> LLM | None:
    s = get_settings()
    if not s.groq_api_key:
        return None
    return LLM(s.groq_api_key, s.groq_model)
