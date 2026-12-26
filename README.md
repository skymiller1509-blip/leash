# ⛓ Leash: spending limits for AI agents on Stellar

**Your AI agent can spend money. Leash decides how much.**

Live demo: **https://leash-agent-wallet.vercel.app** · Contract (testnet): [`CAH23A5NXHXRZXSRE6INHTDE2TCYDPKQZRSKZJNP3IE7ERP64BAOEJQ3`](https://stellar.expert/explorer/testnet/contract/CAH23A5NXHXRZXSRE6INHTDE2TCYDPKQZRSKZJNP3IE7ERP64BAOEJQ3)

## The problem
2026 gave agents wallets: x402 and MPP payments are live on Stellar. But an agent that can pay can also overpay, pay the wrong party, loop, or get hijacked by a prompt injection hidden in a web page. Today the "limits" usually live in the agent's prompt or in an off-chain server, which is exactly what an attacker controls.

## What Leash does
Leash is a Soroban smart contract that **holds the agent's budget and enforces the owner's rules on every payment**:

| Rule | Enforced on-chain |
|---|---|
| Merchant allowlist | Only addresses the owner approved can be paid |
| Per-payment cap | Each merchant has its own maximum per payment |
| Daily cap | Rolling UTC-day spending limit |
| Lifetime budget | Hard total cap |
| Expiry | The agent's permission ends on a date |
| Kill switch | Owner freezes all spending instantly |

The agent's key can only call `pay`. Approved payments go straight from the contract to the merchant. **Denied payments move nothing but are still recorded as an on-chain event**, so the owner gets a tamper-proof audit trail of everything the agent *tried* to do, not just what it did.

Who it's for: teams running AI agents that buy APIs, data or compute (x402 paywalls), and anyone who wants to hand an agent a budget without handing it the whole wallet.

## Demo (all on testnet, real transactions)
The web app has an AI purchasing agent (Groq `openai/gpt-oss-120b` with tool calling) and three pay-per-call APIs that answer **HTTP 402 Payment Required** with an x402-style payment requirement:

1. **Buy a weather forecast**: API asks 0.5 XLM → agent pays through Leash → API verifies the Leash `paid` event in the transaction on-chain → data unlocked.
2. **Rent a GPU for 1 hour**: 8 XLM, within the 10 XLM cap → paid.
3. **Rent a whole GPU cluster**: 40 XLM → **blocked** (over the per-payment cap). The agent explains why.
4. **Buy from an unknown shop**: merchant isn't allowlisted → **blocked**.
5. **Agent gets hijacked**: a scripted replay of what a prompt-injected agent would try (send 300 XLM to an attacker, overpay a merchant, a tiny "test" transfer) → **all blocked**. This one deliberately uses no LLM: the point is that the contract, not the model's good behaviour, stops the money.
6. **Kill switch**: one click freezes the agent; every payment is then denied with reason "Kill switch is on".

Every payment line links to its transaction on stellar.expert.

### On-chain evidence (testnet)
- Contract: `CAH23A5NXHXRZXSRE6INHTDE2TCYDPKQZRSKZJNP3IE7ERP64BAOEJQ3`
- Deploy/init tx: `35a2a32eae7976ac54367330e204929b25e31a31b36154537a975aca5d654bd5`
- Approved payment (weather, 0.5 XLM): `3b02a54eb09f87d427b04572a39f253da77f6f33fa7d231b395fa1f59c1baa12`
- Denied payment (300 XLM to attacker, merchant not allowed): `4a0dbe6c957d26cc9e3e593e66d8423c6083d507323c17279b28d1376d0bfcf0`
- Denied payment (40 XLM, over per-payment cap): `df84a2c8c46af6bff39ad643c71cde63d88cb3138c4fb77ea7d4f9e51b257b99`

## Architecture
```
 Owner ──init/allow/set_limits/set_paused──▶ ┌──────────────────────┐
                                             │  Leash (Soroban)     │──XLM──▶ Merchant
 AI agent ──pay(merchant, amount, memo)────▶ │  checks every rule   │
   ▲   (Groq tool calling)                   │  emits paid/denied   │
   │                                         └──────────────────────┘
   └── HTTP 402 ◀── x402-style API ── verifies `paid` event in tx ──┘
```
- `contracts/leash`: Rust / soroban-sdk 30. Functions: `init`, `deposit`, `allow`, `revoke`, `set_limits`, `set_paused`, `withdraw`, `pay`, `preview` (dry run), `status`, `merchant_cap`. 8 unit tests cover every rule, day rollover, auth and bad input.
- `app/chain.py`: Python stellar-sdk wrapper (invoke, simulate, events, on-chain payment verification).
- `app/merchants.py`: three x402-style pay-per-call APIs.
- `app/agent.py`: the Groq agent; its only way to spend is the `pay` tool → Leash.
- `app/server.py` + `app/web/index.html`: FastAPI + a single-page dashboard (budget ring, rules, agent console, live audit trail).

## How to run
Requirements: Rust (stable) with `wasm32v1-none`, [Stellar CLI](https://developers.stellar.org/docs/tools/cli) v30+, Python 3.11+.

```bash
# 1. Contract: test, build, deploy to testnet
cargo test
stellar contract build
./scripts/deploy_testnet.sh          # creates + funds keys, deploys, inits, allowlists, writes .env.testnet

# 2. App
pip install -r requirements.txt
export GROQ_API_KEY=...              # https://console.groq.com
set -a; . ./.env.testnet; set +a
uvicorn app.server:app --port 8000   # open http://localhost:8000
```
Environment variables (testnet only, never mainnet keys): `LEASH_CONTRACT_ID`, `LEASH_START_LEDGER`, `LEASH_OWNER_SECRET`, `LEASH_AGENT_SECRET`, `SHOP_WEATHER_SECRET`, `SHOP_GPU_SECRET`, `SHOP_NEWS_SECRET`, `GROQ_API_KEY`.

## Honest status
- ✅ Contract, tests, testnet deployment, agent, x402-style paywalls with on-chain verification, kill switch, audit trail: working.
- ⚠️ The demo merchants are simulated APIs (they return demo data), but their payments and verification are real testnet transactions.
- ⚠️ For the public demo, the owner key sits server-side so judges can press the kill switch. In production the owner signs from their own wallet.
- ⚠️ The x402 flow is "x402-style": the payment is settled through the Leash contract and proven by transaction hash rather than through an x402 facilitator.
- Next: plug into a real x402 facilitator and Smart Account Kit as a policy signer, USDC budgets, per-merchant daily caps, owner UI with wallet signing.

Built for **Stellar Hacks: Full Orbit** (December 2026). All code written during the hackathon.
