"""Synthetic provider calls and shared budget accounting. No network."""
from unittest.mock import Mock

import pytest
import requests


@pytest.fixture
def worker(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("THREADS_ACCOUNT", "demo")
    monkeypatch.setenv("OPENAI_CONTENT_ACCOUNTS", "another, demo ,")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4.1-mini")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    monkeypatch.delenv("OPENAI_USD_PER_MILLION", raising=False)
    monkeypatch.delenv("CLAUDE_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_DAILY_BUDGET_USD", "1")
    monkeypatch.setenv("CLAUDE_MONTHLY_BUDGET_USD", "14")
    monkeypatch.setenv("CLAUDE_ECONOMY_RATIO", "0.7")
    post = Mock()
    monkeypatch.setattr(requests, "post", post)
    import bot
    monkeypatch.setattr(bot, "BASE", str(tmp_path))
    monkeypatch.setattr(bot, "ACCOUNT", "demo")
    monkeypatch.setattr(bot, "MY_USERNAME", "other")
    for name in ("tg_alert", "_throttled_warn", "_api_pace", "_api_backoff"):
        monkeypatch.setattr(bot, name, Mock())
    post.return_value.json.return_value = {
        "status": "completed",
        "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 500},
                  "output_tokens": 100, "output_tokens_details": {"reasoning_tokens": 10}},
        "output": [{"type": "reasoning"}, {"type": "message", "content": [
            {"type": "output_text", "text": " hello"}, {"type": "output_text", "text": "! "}]}],
    }
    return bot, post


def test_vision_and_spend(worker):
    bot, post = worker
    blocks = [{"type": "text", "text": "hello"}, {"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": "YWJj"}}]
    assert bot.claude("rules", blocks, timeout=15, max_tokens=90, fast=True) == "hello!"
    assert post.call_args.args == ("https://api.openai.com/v1/responses",)
    kwargs = post.call_args.kwargs
    assert kwargs["timeout"] == 15
    assert kwargs["headers"] == {"Authorization": "Bearer synthetic"}
    assert kwargs["json"] == {
        "model": "gpt-4.1-mini", "instructions": "rules", "max_output_tokens": 90, "store": False,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "hello"},
                   {"type": "input_image", "image_url": "data:image/png;base64,YWJj"}]}],
    }
    status = bot.claude_budget_status()
    assert status["by_model"] == {"openai:gpt-4.1-mini": 0.0004}
    assert status["input_tokens_today"] == status["cache_read_tokens_today"] == 500
    assert status["output_tokens_today"] == 100


@pytest.mark.parametrize("accounts", ["", "DEMO,other", "demo2,@demo,*"])
def test_no_exact_match_uses_claude(worker, monkeypatch, accounts):
    bot, post = worker
    monkeypatch.setenv("OPENAI_CONTENT_ACCOUNTS", accounts)
    monkeypatch.setenv("CLAUDE_API_KEY", "synthetic-claude")
    monkeypatch.delenv("OPENAI_API_KEY")
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"content": [{"type": "text", "text": "original"}]}
    assert bot.claude("rules", "hello") == "original"
    assert post.call_args.args == ("https://api.anthropic.com/v1/messages",)


@pytest.mark.parametrize("name", ["OPENAI_MODEL", "OPENAI_API_KEY"])
def test_missing_config_no_fallback(worker, monkeypatch, name):
    bot, post = worker
    monkeypatch.setenv("CLAUDE_API_KEY", "unused")
    monkeypatch.setenv(name, " ")
    with pytest.raises(RuntimeError, match=name):
        bot.claude("rules", "hello")
    post.assert_not_called()


@pytest.mark.parametrize("status", [400, 401, 403, 500, 504])
def test_http_error_no_fallback(worker, monkeypatch, status):
    bot, post = worker
    monkeypatch.setenv("CLAUDE_API_KEY", "unused")
    post.return_value.raise_for_status.side_effect = requests.HTTPError(response=Mock(status_code=status))
    with pytest.raises(requests.HTTPError):
        bot.claude("rules", "hello")
    post.assert_called_once()


def test_timeout_not_replayed(worker):
    bot, post = worker
    post.side_effect = requests.ReadTimeout()
    with pytest.raises(requests.ReadTimeout):
        bot.claude("rules", "hello")
    post.assert_called_once()


@pytest.mark.parametrize("status", [429, 503])
def test_retry_bills_once(worker, monkeypatch, status):
    bot, post = worker
    monkeypatch.setattr(bot.time, "sleep", Mock())
    post.return_value.raise_for_status.side_effect = [requests.HTTPError(response=Mock(status_code=status)), None]
    assert bot.claude("rules", "hello") == "hello!"
    assert post.call_count == 2
    bot.time.sleep.assert_called_once_with(12)
    bot._api_backoff.assert_called_once_with("openai", 12)
    assert bot.claude_budget_status()["calls_today"] == 1


def test_retry_exhausted(worker, monkeypatch):
    bot, post = worker
    monkeypatch.setattr(bot.time, "sleep", Mock())
    post.return_value.raise_for_status.side_effect = requests.HTTPError(response=Mock(status_code=503))
    with pytest.raises(requests.HTTPError):
        bot.claude("rules", "hello")
    assert post.call_count == 2
    assert bot.claude_budget_status()["calls_today"] == 0


@pytest.mark.parametrize("model", ["gpt-5-mini", "gpt-5-mini-2025-08-07"])
def test_reasoning_headroom_and_actual_usage(worker, monkeypatch, model):
    bot, post = worker
    monkeypatch.setenv("OPENAI_MODEL", model)
    assert bot.claude("rules", "hello", max_tokens=120) == "hello!"
    body = post.call_args.kwargs["json"]
    assert body["model"] == model
    assert body["reasoning"] == {"effort": "low"}
    assert body["max_output_tokens"] == 1144
    status = bot.claude_budget_status()
    assert status["output_tokens_today"] == 100
    assert status["today_usd"] == 0.0003


def test_incomplete_still_billed_and_guarded(worker, monkeypatch):
    bot, post = worker
    monkeypatch.setenv("CLAUDE_DAILY_BUDGET_USD", "0.0005")
    post.return_value.json.return_value["status"] = "incomplete"
    assert bot.claude("rules", "hello") == ""
    assert bot.claude_budget_status()["mode"] == "economy"
    assert bot.claude("rules", "hello", priority="low") == ""
    post.return_value.json.return_value["status"] = "completed"
    assert bot.claude("rules", "hello", priority="high") == "hello!"
    assert bot.claude_budget_status()["mode"] == "capped"
    assert bot.claude("rules", "hello", priority="high") == ""
    assert post.call_count == 2


def test_unknown_model_requires_rates_before_spending(worker, monkeypatch):
    bot, post = worker
    monkeypatch.setenv("OPENAI_MODEL", "example-model")
    with pytest.raises(ValueError, match="OPENAI_USD_PER_MILLION"):
        bot.claude("rules", "hello")
    post.assert_not_called()
    monkeypatch.setenv("OPENAI_USD_PER_MILLION", "2,1,10")
    assert bot.claude("rules", "hello") == "hello!"
    assert bot.claude_budget_status()["month_usd"] == 0.0025
