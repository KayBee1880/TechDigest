import requests

from app.clients.ai_provider import (
    AIProviderClient,
    SummaryResult,
    build_summary_prompt,
    parse_summary_response,
)


class OpenRouterClient(AIProviderClient):
    name = "openrouter"

    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    def summarize(self, text: str, categories: dict[str, str]) -> SummaryResult:
        response = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "messages": [
                    {"role": "user", "content": build_summary_prompt(text, categories)}
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0,
            },
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            error = body["error"]
            detail = error.get("message") if isinstance(error, dict) else error
            code = error.get("code") if isinstance(error, dict) else None
            raise RuntimeError(f"OpenRouter returned an error ({code}): {detail}")
        raw = body["choices"][0]["message"]["content"].strip()
        return parse_summary_response(raw, categories)

    def remaining_free_requests(self) -> int | None:
        """Remaining free-tier requests for today, or None if that can't be determined
        (the key-info call itself fails, or this key has no free-tier quota reported)."""
        try:
            response = requests.get(
                "https://openrouter.ai/api/v1/key",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=10,
            )
            response.raise_for_status()
            quota = response.json()["data"].get("free_model_daily_requests")
            return quota["remaining"] if quota else None
        except Exception:
            return None
