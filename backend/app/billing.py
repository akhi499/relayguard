"""Validated per-model prices, ceilings, and usage from OpenAI-compatible providers."""

import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

from . import config as cfg


class Rates(BaseModel, extra="forbid"):
    input: Decimal
    output: Decimal
    cached: Decimal
    reasoning: Decimal

    def scaled(self):
        result = {}
        for field, value in self.model_dump().items():
            if value < 0 or value > 1000 or value * 1000 != int(value * 1000):
                raise ValueError(
                    "Prices require 0 to 1000 USD per million and at most three decimals"
                )
            result[field] = int(value * 1000)
        if not result["input"] or not result["output"]:
            raise ValueError("Invalid price")
        return result


class Profile(BaseModel, extra="forbid"):
    version: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    valid_until: datetime
    provider: str
    max_input: int = Field(gt=0, le=2000000)
    max_output: int = Field(gt=0, le=1000000)
    standard: Rates
    long_after: int | None = Field(default=None, gt=0)
    long: Rates | None = None
    counted_text: bool = False


def live_profiles():
    path = Path(os.getenv("PRICING_FILE", "rates.json"))
    profiles = json.loads(path.read_text(), parse_float=Decimal)
    models = {}
    for name, entry in profiles.items():
        p = Profile.model_validate(entry)
        if (
            not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", name)
            or p.provider not in cfg.PROVIDERS
        ):
            raise ValueError("Invalid provider or model ID")
        if not os.getenv(cfg.PROVIDERS[p.provider][1]):
            continue
        if (
            p.version.upper().startswith("EXAMPLE")
            or not p.valid_until.tzinfo
            or p.valid_until <= datetime.now(UTC)
        ):
            raise ValueError("Review and date the pricing catalog before starting")
        if bool(p.long_after) != bool(p.long):
            raise ValueError("Incomplete long-context rate")
        base = p.standard.scaled()
        models[name] = dict(
            name=name,
            provider=p.provider,
            mi=p.max_input,
            mo=p.max_output,
            ip=base["input"],
            op=base["output"],
            rates=base,
            long=p.long.scaled() if p.long else None,
            long_after=p.long_after,
            counted=p.counted_text,
            version=p.version,
            expires=p.valid_until.timestamp(),
        )
    if not models:
        raise RuntimeError(
            "Configure a reviewed pricing profile and corresponding provider key"
        )
    return models


def rates(m):
    return m.get("rates") or dict(
        input=m["ip"], output=m["op"], cached=m["ip"], reasoning=m["op"]
    )


def ceiling(m, a, b):
    choices = [rates(m)]
    if m.get("long") and a > m["long_after"]:
        choices.append(m["long"])
    return max(
        a * max(r["input"], r["cached"]) + b * max(r["output"], r["reasoning"])
        for r in choices
    ), a + b


def usage(u, model=None):
    if not isinstance(u, dict):
        return None
    prompt, output = u.get("prompt_tokens"), u.get("completion_tokens")
    i, o = (
        u.get("prompt_tokens_details") or {},
        u.get("completion_tokens_details") or {},
    )
    if not isinstance(i, dict) or not isinstance(o, dict):
        return None
    # An omitted breakdown cannot authorize a discount if a specialty
    # component costs more than its parent token category.
    if model and type(prompt) is int:
        r = (
            model["long"]
            if model.get("long") and prompt > model["long_after"]
            else rates(model)
        )
        if (r["reasoning"] > r["output"] and "reasoning_tokens" not in o) or (
            r["cached"] > r["input"] and "cached_tokens" not in i
        ):
            return None
    cached = i.get("cached_tokens", 0)
    thinking = o.get("reasoning_tokens", 0)
    if not all(
        type(x) is int and 0 <= x <= 10000000
        for x in (prompt, output, cached, thinking)
    ):
        return None
    if not prompt or cached > prompt or thinking > output:
        return None
    if u.get("total_tokens", prompt + output) != prompt + output:
        return None
    return prompt, output, cached, thinking


def price(m, counts):
    a, b, c, d = counts
    r = m["long"] if m.get("long") and a > m["long_after"] else rates(m)
    # Reasoning tokens are included in completion_tokens, never add them twice.
    return (
        (a - c) * r["input"]
        + c * r["cached"]
        + (b - d) * r["output"]
        + d * r["reasoning"]
    )


async def counted_bound(client, chat, m):
    # Count only plain user/assistant text. Unsupported shapes keep the context ceiling.
    if (
        not m.get("counted")
        or chat.tools
        or chat.response_format
        or any(
            msg.role not in ("user", "assistant")
            or not isinstance(msg.content, str)
            or msg.name
            or msg.tool_calls
            or msg.tool_call_id
            for msg in chat.messages
        )
    ):
        return m["mi"]
    name, provider = m["name"], m["provider"]
    key = os.environ[cfg.PROVIDERS[provider][1]]
    messages = [dict(role=x.role, content=x.content) for x in chat.messages]
    if provider == "openai":
        url = "https://api.openai.com/v1/responses/input_tokens"
        headers = {"Authorization": "Bearer " + key}
        body = {"model": name, "input": messages}
        field = "input_tokens"
    elif provider == "anthropic":
        url = "https://api.anthropic.com/v1/messages/count_tokens"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        body = {"model": name, "messages": messages}
        field = "input_tokens"
    else:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{name}:countTokens"
        headers = {"x-goog-api-key": key}
        body = {
            "contents": [
                dict(
                    role="model" if x.role == "assistant" else "user",
                    parts=[{"text": x.content}],
                )
                for x in chat.messages
            ]
        }
        field = "totalTokens"
    try:
        response = await client.post(url, headers=headers, json=body, timeout=4)
        if response.status_code != 200:
            return m["mi"]
        n = response.json()[field]
        if type(n) is not int or n <= 0:
            return m["mi"]
        # Count APIs can serialize differently from chat. Keep a conservative byte
        # floor and framing allowance. Enable only for operator-verified profiles.
        size = len(json.dumps(messages, ensure_ascii=False).encode())
        return min(m["mi"], max(n * 2, size) + 256 + 64 * len(messages))
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return m["mi"]
