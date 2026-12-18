"""pip install openai, then set RELAYGUARD_KEY to a new virtual key."""

import os
from uuid import uuid4

from openai import OpenAI

client = OpenAI(
    base_url=os.getenv("RELAYGUARD_URL", "http://127.0.0.1:8000/v1"),
    api_key=os.environ["RELAYGUARD_KEY"],
    max_retries=0,
)
logical_call = str(uuid4())
response = client.chat.completions.create(
    model=os.getenv("RELAYGUARD_MODEL", "gpt-4o"),
    messages=[{"role": "user", "content": "Explain token limits in one sentence."}],
    max_completion_tokens=64,
    temperature=0,
    extra_headers={"Idempotency-Key": logical_call},
)
print(response.choices[0].message.content)
