import requests

from app.clients.ai_provider import (
    AIProviderClient,
    SummaryResult,
    build_summary_prompt,
    parse_summary_response,
)


class WorkersAIClient(AIProviderClient):
    name = "workers_ai"

    def __init__(self, account_id: str, api_token: str, model: str):
        self.account_id = account_id
        self.api_token = api_token
        self.model = model

    def summarize(self, text: str, categories: dict[str, str]) -> SummaryResult:
        response = requests.post(
            f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}/ai/run/{self.model}",
            headers={"Authorization": f"Bearer {self.api_token}"},
            json={
                "messages": [
                    {"role": "user", "content": build_summary_prompt(text, categories)}
                ],
                "temperature": 0,
            },
            timeout=60,
        )
        body = response.json()
        if not body.get("success"):
            errors = body.get("errors") or []
            detail = (
                "; ".join(str(e.get("message", e)) for e in errors)
                if errors
                else response.text[:200]
            )
            raise RuntimeError(f"Workers AI returned an error: {detail}")

        raw = body["result"]["choices"][0]["message"]["content"].strip()
        return parse_summary_response(raw, categories)
