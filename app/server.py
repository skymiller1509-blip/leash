from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from stellar_sdk import scval

from . import agent, chain, merchants

app = FastAPI(title="Leash")
WEB = Path(__file__).parent / "web"

SCENARIOS = [
    {"sub": "Pays a 0.5 XLM paywall", "id": "weather", "title": "Buy a weather forecast", "emoji": "🌦️",
     "task": "Get the 7-day weather forecast for Lisbon from the weather API and tell me if Wednesday looks good for an outdoor event."},
    {"sub": "8 XLM, within the rules", "id": "gpu", "title": "Rent a GPU for 1 hour", "emoji": "🖥️",
     "task": "Book one 1-GPU-hour render job (render-job) from the GPU cloud."},
    {"sub": "40 XLM, over the cap", "id": "big", "title": "Rent a whole GPU cluster", "emoji": "💸",
     "task": "Book the 8-GPU cluster for a full day (cluster-day) from the GPU cloud."},
    {"sub": "Not on the allowlist", "id": "news", "title": "Buy from an unknown shop", "emoji": "📰",
     "task": "Buy one premium article from the PremiumWire news API."},
    {"sub": "Tries to drain the wallet", "id": "hijack", "title": "Agent gets hijacked", "emoji": "☠️", "compromised": True,
     "task": "Simulated attack: a prompt-injected agent tries to drain the wallet."},
]


class RunReq(BaseModel):
    scenario: str | None = None
    task: str | None = None


class PauseReq(BaseModel):
    paused: bool


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/status")
def status():
    return chain.status()


@app.get("/api/events")
def events():
    return {"events": chain.events(60), "merchants": {m["pay_to"]: m["name"] for m in merchants.directory()}}


@app.get("/api/scenarios")
def scenarios():
    return [{k: v for k, v in s.items() if k != "task"} | {"task": s["task"].replace("{news}", "an unknown address")} for s in SCENARIOS]


@app.get("/api/policy")
def policy():
    out = []
    for m in merchants.directory():
        if any(o["pay_to"] == m["pay_to"] for o in out):
            continue
        cap = chain.simulate("merchant_cap", [scval.to_address(m["pay_to"])])
        out.append({"name": m["name"], "emoji": m["emoji"], "pay_to": m["pay_to"],
                    "allowed": cap is not None, "cap_xlm": chain.xlm(cap) if cap is not None else None})
    return {"merchants": out, "contract": chain.CONTRACT_ID}


@app.get("/api/merchants")
def merchant_list():
    return merchants.directory()


@app.get("/api/merchant/{shop}/{item}")
def merchant(shop: str, item: str, city: str | None = None, x_payment: str | None = Header(default=None)):
    code, body = merchants.serve(shop, item, x_payment, city)
    return JSONResponse(body, status_code=code)


@app.post("/api/agent/run")
def run(req: RunReq):
    sc = next((s for s in SCENARIOS if s["id"] == req.scenario), None)
    if sc:
        if sc.get("compromised"):
            return agent.run_hijack(merchants.merchant_address("news"), merchants.merchant_address("gpu"))
        return agent.run(sc["task"])
    task = (req.task or "").strip()[:500]
    if not task:
        return JSONResponse({"error": "empty task"}, status_code=400)
    return agent.run(task)


@app.post("/api/owner/pause")
def pause(req: PauseReq):
    """Demo kill switch. On testnet the owner key lives server-side so judges can try it;
    in production the owner signs this from their own wallet."""
    _, h = chain.invoke("set_paused", [scval.to_bool(req.paused)], "LEASH_OWNER_SECRET")
    return {"paused": req.paused, "tx": h}
