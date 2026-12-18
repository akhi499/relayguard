"""Provider-specific forwarding. Clients cannot choose hosts, headers or credentials."""

import asyncio
import json
import os
import random
import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from . import config as cfg
from .billing import ceiling, counted_bound


class TextPart(BaseModel, extra="forbid"):
    type: Literal["text"]
    text: str


class Function(BaseModel, extra="forbid"):
    type: Literal["function"]
    function: dict


class FunctionCall(Function):
    id: str


class Message(BaseModel, extra="forbid"):
    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[TextPart] | None = None
    name: str | None = None
    tool_calls: list[FunctionCall] | None = None
    tool_call_id: str | None = None

    @model_validator(mode="after")
    def validate_content(self):
        if self.content is None and not (self.role == "assistant" and self.tool_calls):
            raise ValueError("Missing message content")
        return self


class Chat(BaseModel, extra="forbid", allow_inf_nan=False):
    model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._/-]+$")
    messages: list[Message] = Field(min_length=1, max_length=128)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1, le=65536, strict=True)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=65536, strict=True)
    n: Literal[1] = 1
    stream: bool = False
    stream_options: dict[Literal["include_usage"], bool] | None = None
    stop: str | list[str] | None = None
    seed: int | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    user: str | None = None
    response_format: dict | None = None
    tools: list[Function] | None = Field(default=None, max_length=128)
    tool_choice: Literal["auto", "none", "required"] | Function | None = None
    parallel_tool_calls: bool | None = None

    @model_validator(mode="after")
    def check_limits(self):
        if self.max_tokens and self.max_completion_tokens:
            raise ValueError("Use just one output limit")
        return self

    @property
    def limit(self):
        return self.max_tokens or self.max_completion_tokens or 512


def payload(chat, m):
    data = chat.model_dump(
        exclude_none=True,
        exclude={"max_tokens", "max_completion_tokens", "stream_options", "n"},
    )
    data["model"] = m["name"]
    data["max_completion_tokens" if m["provider"] == "openai" else "max_tokens"] = (
        chat.limit
    )
    if chat.stream:
        data["stream_options"] = {"include_usage": True}
    return data


def mock_tokens(chat):
    return sum(len(str(msg.content).split()) + 4 for msg in chat.messages), min(
        chat.limit, 10
    )


async def bounds(http, chat, m):
    a, b = (
        mock_tokens(chat)
        if cfg.MOCK
        else (await counted_bound(http, chat, m), chat.limit)
    )
    return ceiling(m, a, b)


class Failure(Exception):
    def __init__(self, status, reason="upstream_error", free=False):
        self.status, self.reason, self.free = status, reason, free


async def mock(chat, m, forced=None):
    await asyncio.sleep(random.uniform(0.04, 0.19))
    if forced == "timeout":
        raise Failure(504, "ttft_timeout", True)
    if forced == "429" or (not forced and random.random() < 0.025):
        raise Failure(429, free=True)
    a, b = mock_tokens(chat)
    usage = dict(prompt_tokens=a, completion_tokens=b, total_tokens=a + b)
    info = dict(id="chatcmpl-" + uuid4().hex, model=m["name"], created=int(time.time()))
    words = "Mock response received. Your request passed the configured guardrail checks.".split()[
        :b
    ]
    if not chat.stream:
        yield dict(
            **info,
            object="chat.completion",
            choices=[
                dict(
                    index=0,
                    message=dict(role="assistant", content=" ".join(words)),
                    finish_reason="stop",
                )
            ],
            usage=usage,
        )
        return
    info["object"] = "chat.completion.chunk"
    for i, w in enumerate(words):
        delta = dict(content=(" " if i else "") + w)
        if not i:
            delta["role"] = "assistant"
        yield dict(**info, choices=[dict(index=0, delta=delta, finish_reason=None)])
        await asyncio.sleep(0.035)
    yield dict(**info, choices=[dict(index=0, delta={}, finish_reason="stop")])
    yield dict(**info, choices=[], usage=usage)


async def events(response):
    # SSE record boundaries can straddle arbitrary network packets.
    pending = bytearray()
    async for part in response.aiter_bytes():
        pending.extend(part)
        while (end := pending.find(b"\n")) != -1:
            if end > 262144:
                raise Failure(502)
            line = bytes(pending[:end]).strip()
            del pending[: end + 1]
            if not line.startswith(b"data:"):
                continue
            value = line[5:].strip()
            if value == b"[DONE]":
                return
            data = json.loads(value)
            if not isinstance(data, dict) or data.get("error"):
                raise Failure(502)
            yield data
        if len(pending) > 262144:
            raise Failure(502)
    raise Failure(502, "stream_interrupted")


async def dispatch(http, chat, m, forced=None):
    if cfg.MOCK:
        async for item in mock(chat, m, forced):
            yield item
        return
    url, secret = cfg.PROVIDERS[m["provider"]]
    headers = {
        "Authorization": "Bearer " + os.environ[secret],
        "Accept-Encoding": "identity",
    }
    async with http.stream(
        "POST", url, headers=headers, json=payload(chat, m)
    ) as response:
        status = response.status_code
        if status != 200:
            # Never relay provider error text or headers.
            if status == 429 or 500 <= status < 600:
                raise Failure(status, free=status == 429)
            raise Failure(
                400 if status in (400, 422) else 424,
                "provider_rejected",
                status in (400, 401, 403, 404, 422),
            )
        if chat.stream:
            async for item in events(response):
                yield item
        else:
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 4 * 1024 * 1024:
                    raise Failure(502)
            result = json.loads(body)
            if not isinstance(result, dict) or not result.get("choices"):
                raise Failure(502)
            yield result


async def first(source, stream):
    prelude = []
    for _ in range(16):
        item = await anext(source)
        prelude.append(item)
        if not stream or any(
            c.get("delta", {}).get("content") for c in item.get("choices", [])
        ):
            return prelude, True
        if any(c.get("delta", {}).get("tool_calls") for c in item.get("choices", [])):
            return prelude, True
        if any(c.get("finish_reason") for c in item.get("choices", [])):
            return prelude, False
        if len(json.dumps(item)) > 8192:
            break
    raise Failure(502)


BREAK = """
local n=redis.call('INCR',KEYS[1])
redis.call('EXPIRE',KEYS[1],ARGV[2])
if n>=tonumber(ARGV[1]) then
 redis.call('SET',KEYS[2],'1','EX',ARGV[2])
 redis.call('DEL',KEYS[1])
end
"""


async def failure(r, circuit):
    await r.register_script(BREAK)(
        keys=[circuit + ":fails", circuit], args=[cfg.FAILURES, cfg.COOLDOWN]
    )
