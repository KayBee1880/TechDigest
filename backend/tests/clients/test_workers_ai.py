import json
from unittest.mock import Mock, patch

import pytest

from app.clients.workers_ai import WorkersAIClient

CATEGORIES = {
    "Security": "vulnerabilities, exploits, breaches",
    "Web Development": "browsers, frameworks, web APIs",
    "Other": "anything that does not fit above",
}


def _success_response(content: str):
    return Mock(
        json=Mock(
            return_value={
                "success": True,
                "errors": [],
                "result": {"choices": [{"message": {"content": content}}]},
            }
        )
    )


@patch("app.clients.workers_ai.requests.post")
def test_summarize_returns_parsed_summary_and_category(mock_post):
    mock_post.return_value = _success_response(
        json.dumps({"summary": "  A concise summary.  \n", "category": "Security"})
    )

    client = WorkersAIClient(
        account_id="acct-123", api_token="test-token", model="@cf/meta/test-model"
    )
    result = client.summarize("some article body", CATEGORIES)

    assert result.summary == "A concise summary."
    assert result.category == "Security"

    called_url, called_kwargs = mock_post.call_args
    assert called_url[0] == (
        "https://api.cloudflare.com/client/v4/accounts/acct-123/ai/run/@cf/meta/test-model"
    )
    assert called_kwargs["headers"]["Authorization"] == "Bearer test-token"
    assert "some article body" in called_kwargs["json"]["messages"][0]["content"]
    assert "Security: vulnerabilities, exploits, breaches" in (
        called_kwargs["json"]["messages"][0]["content"]
    )
    assert called_kwargs["json"]["temperature"] == 0


@patch("app.clients.workers_ai.requests.post")
def test_summarize_raises_descriptive_error_on_a_real_failure_response(mock_post):
    # Matches the real shape Cloudflare returns for a bad request (verified against the
    # real API with an invalid model name): success=False alongside an errors array,
    # independent of the HTTP status code.
    mock_post.return_value = Mock(
        json=Mock(
            return_value={
                "success": False,
                "errors": [{"code": 7000, "message": "No route for that URI"}],
                "messages": [],
                "result": None,
            }
        )
    )

    client = WorkersAIClient(account_id="acct-123", api_token="test-token", model="bad-model")

    with pytest.raises(RuntimeError, match="No route for that URI"):
        client.summarize("x", CATEGORIES)


@patch("app.clients.workers_ai.requests.post")
def test_summarize_falls_back_to_other_for_unrecognized_category(mock_post):
    mock_post.return_value = _success_response(
        json.dumps({"summary": "A summary.", "category": "Not A Real One"})
    )

    client = WorkersAIClient(account_id="acct-123", api_token="test-token", model="some-model")
    result = client.summarize("x", CATEGORIES)

    assert result.category == "Other"


@patch("app.clients.workers_ai.requests.post")
def test_summarize_falls_back_when_response_is_not_valid_json(mock_post):
    mock_post.return_value = _success_response("Not JSON at all, just plain text.")

    client = WorkersAIClient(account_id="acct-123", api_token="test-token", model="some-model")
    result = client.summarize("x", CATEGORIES)

    assert result.summary == "Not JSON at all, just plain text."
    assert result.category == "Other"
