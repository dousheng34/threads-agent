"""Opt-in OpenAI Responses adapter for the bot's text and vision calls."""
import math
import os
import re

import requests


# Standard USD per million uncached input, cached input, output tokens.
_RATES = {
    "gpt-4o": (2.50, 1.25, 10),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "gpt-4.1": (2, 0.50, 8),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
    "gpt-4.1-nano": (0.10, 0.025, 0.40),
    "gpt-5": (1.25, 0.125, 10),
    "gpt-5-mini": (0.25, 0.025, 2),
    "gpt-5-nano": (0.05, 0.005, 0.40),
    "gpt-5.1": (1.25, 0.125, 10),
    "gpt-5.2": (1.75, 0.175, 14),
    "gpt-5.4": (2.50, 0.25, 15),
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-5.4-nano": (0.20, 0.02, 1.25),
    "gpt-5.5": (5, 0.50, 30),
}


def enabled(account):
    accounts = os.getenv("OPENAI_CONTENT_ACCOUNTS", "").split(",")
    return bool(account) and account in (item.strip() for item in accounts)


def _rates(model):
    override = os.getenv("OPENAI_USD_PER_MILLION", "").strip()
    if override:
        try:
            rates = tuple(float(n) for n in override.split(","))
        except ValueError:
            rates = ()
        if len(rates) == 3 and all(math.isfinite(n) and n > 0 for n in rates):
            return rates
        raise ValueError("OPENAI_USD_PER_MILLION requires three positive rates")
    if model not in _RATES:
        raise ValueError("Set OPENAI_USD_PER_MILLION for this OPENAI_MODEL")
    return _RATES[model]


def _block(block):
    if block["type"] == "text":
        return {"type": "input_text", "text": block["text"]}
    if block["type"] == "image":
        source = block["source"]
        if source["type"] == "base64":
            return {"type": "input_image",
                    "image_url": f"data:{source['media_type']};base64,{source['data']}"}
    raise ValueError("Unsupported OpenAI input block")


def respond(system, content, max_tokens, timeout):
    key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_MODEL", "").strip()
    if not key or not model:
        raise RuntimeError("OpenAI routing requires OPENAI_API_KEY and OPENAI_MODEL")
    base = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model)
    input_rate, cache_rate, output_rate = _rates(base)
    body = {
        "model": model, "store": False, "instructions": system,
        "max_output_tokens": max(int(max_tokens or 64), 64),
        "input": [{"role": "user", "content": [_block(b) for b in content]}],
    }
    # Only known standard GPT-5 variants; custom/pro models may reject low.
    if base.startswith("gpt-5") and base in _RATES:
        body["reasoning"] = {"effort": "low"}
        body["max_output_tokens"] += 1024
    response = requests.post("https://api.openai.com/v1/responses",
                             headers={"Authorization": f"Bearer {key}"},
                             json=body, timeout=timeout, allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    usage = data.get("usage")
    if not usage:
        raise RuntimeError("Missing OpenAI usage")
    # Responses includes cached tokens in input and reasoning tokens in output.
    cached = int((usage.get("input_tokens_details") or {}).get("cached_tokens", 0))
    uncached = int(usage["input_tokens"]) - cached
    output = int(usage["output_tokens"])
    cost = (uncached * input_rate + cached * cache_rate + output * output_rate) / 1_000_000
    counts = {"input_tokens": uncached, "cache_read_input_tokens": cached, "output_tokens": output}
    # Bill incomplete/refused responses, but never publish partial text.
    text = []
    if data.get("status") == "completed" and not data.get("error"):
        for item in data.get("output", []):
            if item.get("type") == "message":
                for part in item.get("content", []):
                    if part.get("type") == "refusal":
                        return "", model, counts, cost
                    if part.get("type") == "output_text":
                        text.append(part["text"])
    return "".join(text).strip(), model, counts, cost
