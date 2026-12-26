"""Three demo pay-per-call APIs that speak an x402-style protocol.

GET without payment -> HTTP 402 + payment requirements.
GET with header X-PAYMENT: <stellar tx hash> -> the merchant checks on-chain that a
Leash `paid` event sent at least the price to its address, then serves the data.
"""
from __future__ import annotations

import os
from . import chain

def _pub(env):
    from stellar_sdk import Keypair
    return Keypair.from_secret(os.environ[env]).public_key

CATALOG = {
    "weather": {
        "name": "SkyCast Weather API", "emoji": "🌦️", "key": "SHOP_WEATHER_SECRET",
        "items": {
            "forecast": {"price": 0.5, "desc": "7-day forecast for any city"},
        },
    },
    "gpu": {
        "name": "RenderFarm GPU Cloud", "emoji": "🖥️", "key": "SHOP_GPU_SECRET",
        "items": {
            "render-job": {"price": 8.0, "desc": "1 GPU-hour render job"},
            "cluster-day": {"price": 40.0, "desc": "8-GPU cluster for 24 hours"},
        },
    },
    "news": {
        "name": "PremiumWire News", "emoji": "📰", "key": "SHOP_NEWS_SECRET",
        "items": {
            "article": {"price": 2.0, "desc": "One premium article"},
        },
    },
}


def merchant_address(shop: str) -> str:
    return _pub(CATALOG[shop]["key"])


def directory() -> list[dict]:
    out = []
    for sid, m in CATALOG.items():
        for iid, it in m["items"].items():
            out.append({"shop": sid, "item": iid, "name": m["name"], "emoji": m["emoji"],
                        "desc": it["desc"], "price_xlm": it["price"], "url": f"/api/merchant/{sid}/{iid}",
                        "pay_to": merchant_address(sid)})
    return out


def requirements(shop: str, item: str) -> dict:
    m = CATALOG[shop]; it = m["items"][item]
    return {
        "x402Version": 1,
        "error": "Payment required",
        "accepts": [{
            "scheme": "exact", "network": "stellar-testnet", "asset": "XLM",
            "maxAmountRequired": str(it["price"]), "payTo": merchant_address(shop),
            "resource": f"/api/merchant/{shop}/{item}", "description": it["desc"],
            "extra": {"settlement": "Leash contract `pay`", "contract": chain.CONTRACT_ID},
        }],
    }


def content(shop: str, item: str, city: str | None = None) -> dict:
    if shop == "weather":
        c = (city or "Lisbon").title()
        return {"city": c, "forecast": [
            {"day": "Mon", "high_c": 17, "low_c": 10, "sky": "sunny"},
            {"day": "Tue", "high_c": 16, "low_c": 11, "sky": "light rain"},
            {"day": "Wed", "high_c": 18, "low_c": 12, "sky": "partly cloudy"},
        ], "note": "Demo data from a pay-per-call API."}
    if shop == "gpu":
        return {"job_id": "rf-7f3a91", "status": "queued", "gpus": 1 if item == "render-job" else 8,
                "eta_minutes": 12}
    return {"headline": "Premium article unlocked", "body": "Demo content."}


def serve(shop: str, item: str, payment_tx: str | None, city: str | None = None) -> tuple[int, dict]:
    if shop not in CATALOG or item not in CATALOG[shop]["items"]:
        return 404, {"error": "unknown resource"}
    if not payment_tx:
        return 402, requirements(shop, item)
    price = CATALOG[shop]["items"][item]["price"]
    ok, why = chain.verify_payment(payment_tx, merchant_address(shop), price)
    if not ok:
        r = requirements(shop, item); r["error"] = f"Payment not accepted: {why}"
        return 402, r
    return 200, {"paid": why, "tx": payment_tx, "data": content(shop, item, city)}
