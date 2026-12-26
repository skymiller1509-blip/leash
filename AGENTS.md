# AGENTS.md
Leash = Soroban spending-policy contract for AI agents + Python demo app.
- Test contract: `cargo test`  ·  Build: `stellar contract build`
- Deploy to testnet: `./scripts/deploy_testnet.sh` (writes `.env.testnet`)
- Run app: `pip install -r requirements.txt && set -a && . ./.env.testnet && set +a && GROQ_API_KEY=... uvicorn app.server:app --port 8000`
- Never use mainnet keys. Secrets live only in `.env.testnet` (gitignored).
