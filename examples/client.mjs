// Node 22+. Keep credentials in a server-side environment.
import { randomUUID } from "node:crypto";
const base = process.env.RELAYGUARD_URL || "http://127.0.0.1:8000/v1";
const id = randomUUID(); // Keep this value across retries of one logical call.
const response = await fetch(base + "/chat/completions", {
  method: "POST",
  redirect: "error",
  headers: {
    Authorization: "Bearer " + process.env.RELAYGUARD_KEY,
    "Idempotency-Key": id,
    "Content-Type": "application/json",
  },
  body: JSON.stringify({
    model: process.env.RELAYGUARD_MODEL || "gpt-4o",
    messages: [
      { role: "user", content: "Explain token limits in one sentence." },
    ],
    max_completion_tokens: 64,
    temperature: 0,
  }),
});
const body = await response.json();
if (!response.ok) throw Error(body.error?.code || "Gateway unavailable");
console.log(body.choices[0].message.content);
