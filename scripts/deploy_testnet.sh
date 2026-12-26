#!/usr/bin/env bash
# Deploys a fresh Leash to Stellar testnet and writes .env.testnet. Testnet only.
set -euo pipefail
N="--network testnet"
for k in leash-owner leash-agent shop-weather shop-gpu shop-news; do
  stellar keys generate "$k" $N --fund --overwrite
done
XLM=$(stellar contract id asset --asset native $N)
WASM=target/wasm32v1-none/release/leash.wasm
[ -f "$WASM" ] || stellar contract build
ID=$(stellar contract deploy --wasm "$WASM" --source leash-owner $N)
START=$(curl -s https://soroban-testnet.stellar.org -X POST -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"getLatestLedger"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["result"]["sequence"]-50)')
EXP=$(python3 -c 'import time;print(int(time.time())+30*86400)')
inv(){ stellar contract invoke --id "$ID" --source leash-owner $N -- "$@"; }
inv init --owner leash-owner --agent leash-agent --token "$XLM" \
  --policy "{\"daily_cap\":\"500000000\",\"total_cap\":\"50000000000\",\"expires_at\":$EXP,\"paused\":false}"
inv deposit --from leash-owner --amount 50000000000
inv allow --merchant shop-weather --max_per_payment 10000000     # 1 XLM
inv allow --merchant shop-gpu --max_per_payment 100000000        # 10 XLM
{
  echo "LEASH_CONTRACT_ID=$ID"; echo "LEASH_START_LEDGER=$START"
  for k in leash-owner leash-agent shop-weather shop-gpu shop-news; do
    echo "$(echo "$k" | tr a-z- A-Z_)_SECRET=$(stellar keys show "$k")"
  done
} > .env.testnet
echo "Deployed $ID"
