"""Thin wrapper around the Leash Soroban contract on Stellar testnet."""
from __future__ import annotations

import os
import time
from functools import lru_cache

from stellar_sdk import Keypair, Network, SorobanServer, TransactionBuilder, scval, xdr
from stellar_sdk.soroban_rpc import EventFilter, EventFilterType, GetTransactionStatus, SendTransactionStatus

RPC_URL = os.getenv("STELLAR_RPC_URL", "https://soroban-testnet.stellar.org")
PASSPHRASE = Network.TESTNET_NETWORK_PASSPHRASE
CONTRACT_ID = os.environ.get("LEASH_CONTRACT_ID", "")
START_LEDGER = int(os.getenv("LEASH_START_LEDGER", "0"))
STROOPS = 10_000_000

REASONS = {
    1: "Kill switch is on",
    2: "Agent's permission has expired",
    3: "Merchant is not on the allowlist",
    4: "Over the per-payment cap for this merchant",
    5: "Over today's spending cap",
    6: "Over the lifetime budget",
    7: "Not enough funds in the Leash",
    8: "Invalid amount",
}


@lru_cache(maxsize=1)
def server() -> SorobanServer:
    return SorobanServer(RPC_URL)


def kp(env_name: str) -> Keypair:
    return Keypair.from_secret(os.environ[env_name])


def xlm(stroops: int | str) -> float:
    return int(stroops) / STROOPS


def _native(v):
    if isinstance(v, xdr.SCVal):
        return scval.to_native(v)
    return v


def invoke(fn: str, args: list, signer_env: str, timeout: int = 40) -> tuple[object, str]:
    """Simulate, sign, submit and wait. Returns (decoded return value, tx hash)."""
    signer = kp(signer_env)
    srv = server()
    acct = srv.load_account(signer.public_key)
    tx = (
        TransactionBuilder(acct, PASSPHRASE, base_fee=1_000_000)
        .append_invoke_contract_function_op(CONTRACT_ID, fn, args)
        .set_timeout(60)
        .build()
    )
    tx = srv.prepare_transaction(tx)
    tx.sign(signer)
    sent = srv.send_transaction(tx)
    if sent.status == SendTransactionStatus.ERROR:
        raise RuntimeError(f"send failed: {sent.error_result_xdr}")
    h = sent.hash
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = srv.get_transaction(h)
        if r.status == GetTransactionStatus.SUCCESS:
            ret = None
            if r.result_meta_xdr:
                meta = xdr.TransactionMeta.from_xdr(r.result_meta_xdr)
                for attr in ("v4", "v3"):
                    m = getattr(meta, attr, None)
                    if m is not None and m.soroban_meta is not None:
                        rv = getattr(m.soroban_meta, "return_value", None)
                        if rv is not None:
                            ret = scval.to_native(rv)
                        break
            if ret is None and getattr(r, "return_value", None):
                ret = scval.to_native(xdr.SCVal.from_xdr(r.return_value))
            return ret, h
        if r.status == GetTransactionStatus.FAILED:
            raise RuntimeError(f"transaction failed: {h}")
        time.sleep(1.2)
    raise TimeoutError(f"timed out waiting for {h}")


def simulate(fn: str, args: list) -> object:
    """Read-only call (no signature, no fee)."""
    srv = server()
    src = kp("LEASH_AGENT_SECRET").public_key
    acct = srv.load_account(src)
    tx = (
        TransactionBuilder(acct, PASSPHRASE, base_fee=100)
        .append_invoke_contract_function_op(CONTRACT_ID, fn, args)
        .set_timeout(30)
        .build()
    )
    sim = srv.simulate_transaction(tx)
    if sim.error:
        raise RuntimeError(sim.error)
    return scval.to_native(xdr.SCVal.from_xdr(sim.results[0].xdr))


def decision(ret) -> dict:
    """Decode the contract's Decision enum: ['Approved', left] or ['Denied', reason]."""
    kind, val = ret[0], ret[1]
    kind = kind.decode() if isinstance(kind, bytes) else str(kind)
    if kind == "Approved":
        return {"approved": True, "left_today_xlm": xlm(val)}
    code = int(val)
    return {"approved": False, "reason_code": code, "reason": REASONS.get(code, f"code {code}")}


def status() -> dict:
    s = simulate("status", [])
    p = s["policy"]
    return {
        "contract": CONTRACT_ID,
        "owner": str(s["owner"].address if hasattr(s["owner"], "address") else s["owner"]),
        "agent": str(s["agent"].address if hasattr(s["agent"], "address") else s["agent"]),
        "balance_xlm": xlm(s["balance"]),
        "spent_today_xlm": xlm(s["spent_today"]),
        "spent_total_xlm": xlm(s["spent_total"]),
        "remaining_today_xlm": xlm(s["remaining_today"]),
        "daily_cap_xlm": xlm(p["daily_cap"]),
        "total_cap_xlm": xlm(p["total_cap"]),
        "expires_at": int(p["expires_at"]),
        "paused": bool(p["paused"]),
        "payments": int(s["payments"]),
        "denials": int(s["denials"]),
    }


def addr(a) -> str:
    return str(a.address) if hasattr(a, "address") else str(a)


def events(limit: int = 60) -> list[dict]:
    srv = server()
    latest = srv.get_latest_ledger().sequence
    start = max(START_LEDGER, latest - 110_000)
    out: list[dict] = []
    cursor = None
    for _ in range(6):
        kwargs = dict(filters=[EventFilter(event_type=EventFilterType.CONTRACT, contract_ids=[CONTRACT_ID])], limit=200)
        if cursor:
            r = srv.get_events(cursor=cursor, **kwargs)
        else:
            r = srv.get_events(start_ledger=start, **kwargs)
        for e in r.events:
            topics = [_native(xdr.SCVal.from_xdr(t)) for t in e.topic]
            val = _native(xdr.SCVal.from_xdr(e.value))
            kind = topics[0].decode() if isinstance(topics[0], bytes) else str(topics[0])
            item = {"kind": kind, "tx": e.transaction_hash, "ledger": e.ledger, "at": str(e.ledger_close_at)}
            if kind == "paid":
                item.update(merchant=addr(topics[1]), amount_xlm=xlm(val[0]), memo=str(val[1]))
            elif kind == "denied":
                item.update(merchant=addr(topics[1]), amount_xlm=xlm(val[0]), reason_code=int(val[1]),
                            reason=REASONS.get(int(val[1]), ""), memo=str(val[2]))
            elif kind == "paused":
                item.update(paused=bool(val))
            elif kind in ("allow",):
                item.update(merchant=addr(topics[1]), cap_xlm=xlm(val))
            elif kind == "deposit":
                item.update(amount_xlm=xlm(val))
            out.append(item)
        if len(r.events) < 200:
            break
        cursor = r.cursor
    return out[-limit:][::-1]


def verify_payment(tx_hash: str, merchant: str, min_xlm: float) -> tuple[bool, str]:
    """x402-style check: did a Leash `paid` event send >= price to this merchant in this tx?"""
    srv = server()
    try:
        r = srv.get_transaction(tx_hash)
    except Exception as e:  # noqa: BLE001
        return False, f"lookup failed: {e}"
    if r.status != GetTransactionStatus.SUCCESS:
        return False, f"transaction status {r.status}"
    meta = xdr.TransactionMeta.from_xdr(r.result_meta_xdr)
    evs = []
    if getattr(meta, "v4", None) is not None:
        for op in meta.v4.operations or []:
            evs += list(op.events or [])
    elif getattr(meta, "v3", None) is not None and meta.v3.soroban_meta is not None:
        evs += list(meta.v3.soroban_meta.events or [])
    for ev in evs:
        cid = ev.contract_id
        if cid is None:
            continue
        from stellar_sdk import StrKey
        if StrKey.encode_contract(cid.contract_id.hash if hasattr(cid, "contract_id") else cid.hash) != CONTRACT_ID:
            continue
        body = ev.body.v0
        topics = [scval.to_native(t) for t in body.topics]
        k = topics[0].decode() if isinstance(topics[0], bytes) else str(topics[0])
        if k == "paid" and addr(topics[1]) == merchant:
            amount = xlm(scval.to_native(body.data)[0])
            if amount + 1e-9 >= min_xlm:
                return True, f"paid {amount} XLM via Leash"
            return False, f"paid only {amount} XLM"
    return False, "no Leash payment to this merchant in that transaction"
