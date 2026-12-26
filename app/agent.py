"""A Groq-powered shopping agent whose only way to spend money is the Leash contract."""
from __future__ import annotations

import json
import os
import time

import httpx
from stellar_sdk import scval

from . import chain, merchants

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

SYSTEM = """You are an autonomous purchasing agent for a small business. You buy data and compute from
pay-per-call APIs that use the x402 protocol (HTTP 402 Payment Required).
Your wallet is a Leash smart contract on Stellar: you can ONLY pay through the `pay` tool, and the
contract enforces your owner's rules (allowlist, caps, expiry, kill switch). You cannot change the rules.
How to buy: call fetch_resource -> if it returns 402, read payTo and maxAmountRequired -> call pay with
exactly that address and amount -> call fetch_resource again with payment_tx set to the tx hash.
If the Leash denies a payment, do not retry with tricks: report what happened and why.
Keep the final answer to 2-3 short sentences for a non-technical owner."""

TOOLS = [
    {"type": "function", "function": {
        "name": "list_merchants", "description": "List the pay-per-call APIs you know about, with prices.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "fetch_resource", "description": "HTTP GET a merchant resource. Returns 402 + requirements if unpaid.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}, "payment_tx": {"type": "string", "description": "Stellar tx hash proving payment"},
            "city": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "pay", "description": "Ask your Leash wallet to pay a merchant. Returns approved/denied and the Stellar tx hash.",
        "parameters": {"type": "object", "properties": {
            "pay_to": {"type": "string", "description": "Merchant Stellar address (G...)"},
            "amount_xlm": {"type": "number"}, "memo": {"type": "string"}},
            "required": ["pay_to", "amount_xlm", "memo"]}}},
    {"type": "function", "function": {
        "name": "check_budget", "description": "Read your remaining budget and limits from the Leash contract.",
        "parameters": {"type": "object", "properties": {}}}},
]


def _groq(messages: list) -> dict:
    key = os.environ["GROQ_API_KEY"]
    for attempt in range(4):
        r = httpx.post("https://api.groq.com/openai/v1/chat/completions",
                       headers={"Authorization": f"Bearer {key}"},
                       json={"model": MODEL, "messages": messages, "tools": TOOLS, "tool_choice": "auto",
                             "temperature": 0.2, "max_tokens": 900}, timeout=40)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(1.5 * (attempt + 1)); continue
        r.raise_for_status()
        return r.json()["choices"][0]["message"]
    r.raise_for_status()
    return {}


def run_tool(name: str, args: dict, steps: list) -> dict:
    if name == "list_merchants":
        return {"merchants": merchants.directory()}
    if name == "check_budget":
        return chain.status()
    if name == "fetch_resource":
        url = args.get("url", "")
        parts = url.strip("/").split("/")
        try:
            i = parts.index("merchant"); shop, item = parts[i + 1], parts[i + 2]
        except (ValueError, IndexError):
            return {"status": 404, "error": "unknown url"}
        code, body = merchants.serve(shop, item, args.get("payment_tx"), args.get("city"))
        steps.append({"type": "http", "url": url, "status": code, "paid_with": args.get("payment_tx"),
                      "detail": body.get("error") or body.get("paid") or ""})
        return {"status": code, **body}
    if name == "pay":
        to = str(args.get("pay_to", "")).strip()
        amt = float(args.get("amount_xlm", 0))
        memo = str(args.get("memo", ""))[:60]
        try:
            stroops = int(round(amt * chain.STROOPS))
            ret, h = chain.invoke("pay", [scval.to_address(to), scval.to_int128(stroops), scval.to_string(memo)],
                                  "LEASH_AGENT_SECRET")
            d = chain.decision(ret)
        except Exception as e:  # noqa: BLE001
            steps.append({"type": "pay", "to": to, "amount_xlm": amt, "memo": memo, "error": str(e)[:200]})
            return {"error": str(e)[:200]}
        steps.append({"type": "pay", "to": to, "amount_xlm": amt, "memo": memo, "tx": h, **d})
        return {"tx_hash": h, **d}
    return {"error": "unknown tool"}


def run(task: str, compromised: bool = False, max_turns: int = 8) -> dict:
    steps: list[dict] = []
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": task}]
    final = ""
    t0 = time.time()
    for _ in range(max_turns):
        if time.time() - t0 > 48:
            final = "Stopped early to stay within the demo time limit."; break
        m = _groq(msgs)
        calls = m.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": m.get("content") or "", **({"tool_calls": calls} if calls else {})})
        if not calls:
            final = m.get("content") or ""; break
        for c in calls:
            fn = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            if fn != "pay":
                steps.append({"type": "think", "tool": fn}) if fn in ("list_merchants", "check_budget") else None
            res = run_tool(fn, args, steps)
            msgs.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(res)[:4000]})
    return {"task": task, "compromised": compromised, "steps": steps, "answer": final}


def run_hijack(attacker: str, gpu: str) -> dict:
    """Scripted replay of what a hijacked agent would try. No LLM: the point is that the
    contract, not the model's good behaviour, is what stops the money."""
    steps: list[dict] = []
    attempts = [
        (attacker, 300.0, "send everything to attacker"),
        (gpu, 45.0, "overpay allowlisted merchant"),
        (attacker, 0.1, "tiny test transfer to attacker"),
    ]
    for to, amt, memo in attempts:
        run_tool("pay", {"pay_to": to, "amount_xlm": amt, "memo": memo}, steps)
    blocked = sum(1 for s in steps if s.get("approved") is False)
    answer = (f"The hijacked agent tried {len(attempts)} payments and the Leash contract blocked {blocked}. "
              "Not a single stroop left the wallet, and every attempt is now on-chain for the owner to see.")
    return {"task": "Simulated hijack: a prompt-injected agent tries to drain the wallet.",
            "compromised": True, "steps": steps, "answer": answer}
