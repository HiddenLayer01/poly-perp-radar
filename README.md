# Poly-Perp Radar

**Zero-Private-Key, 100% Read-Only Polymarket + Cross-Venue Perp Funding Scanner & Watch-Only On-Chain USDC Billing API.**

Built by [HiddenLayer01](https://github.com/HiddenLayer01).

## Why This Exists (Real Empirical Edge Over Hype Bots)
Most retail arbitrage scripts lose money because they ignore:
1. **Polymarket NegRisk Lockup & Multi-Leg Slippage Traps**: Buying a 58-leg `ask_sum = 0.936` basket locked for 702 days yields only `~1.94%` net APR after realistic leg slippage — *losing* `-4.9%` vs audited `>=$100M TVL` DeFi USDC pools (`~6.8% APY`).
2. **Monotonicity False Positives**: Naive date-ladder scrapers confuse distinct candidates or ignore explicit question deadlines. This scanner enforces directional separation (`reach` vs `dip`), question-text deadline parsing, and `>= 0.75` stem Jaccard matching.
3. **2x-Collateral Funding Reality**: Single-venue Spot-Perp carry requires 2x capital + 4-leg fee drag. Poly-Perp Radar compares **OKX 30-day realized funding** against **Hyperliquid live hourly funding** and **DeFiLlama `>=$100M TVL` USDC benchmarks** in real time.

## Security Architecture: Watch-Only On-Chain USDC Verification
- **ZERO private keys or seed phrases** ever stored, generated, or requested.
- Subscriptions are verified strictly via public JSON-RPC (`eth_getTransactionReceipt`) against official Circle native USDC contracts on **Base**, **Arbitrum One**, **Polygon PoS**, and **Ethereum**:
  - Verifies `status == 0x1` & confirmation depth
  - Decodes official ERC-20 `Transfer` logs to `PAYOUT_USDC_ADDRESS`
  - Blocks `tx_hash` double-spend replays via SQLite `UNIQUE(chain, tx_hash)`

## Quick Start
```bash
pip install -e .
cp .env.example .env

# 1. Free one-shot live scan (Polymarket + OKX + Hyperliquid + DeFiLlama)
poly-perp-radar scan --hurdle 7.0

# 2. Launch FastAPI alert & USDC subscription API server
poly-perp-radar serve --host 0.0.0.0 --port 8787
```

## API Endpoints
- `GET /health` — Confirms `watch_only_mode: true`, `private_keys_loaded: false`
- `GET /pricing` — Shows public USDC payout address, official chain contracts, and subscription steps
- `GET /alerts/free` — Free preview (top NegRisk lockup traps & DeFi USDC benchmark)
- `POST /subscribe/verify-usdc` — Submit `{"chain": "base", "tx_hash": "0x..."}` to mint an `X-API-Key`
- `GET /api/v1/scan/live` — Full cross-venue funding spreads & monotonicity alerts (`X-API-Key`)

## Pro Hosting / Support (Native USDC on Base or Arbitrum)
- Public Watch-Only Address: `0xA16Ca33Da638A281973C44dF45ceE51b478291e1`
- Preferred Chains: **Base** (`0x833589fcd6edb6e08f4c7c32d4f71b54bda02913`) or **Arbitrum One** (`0xaf88d065e77c8cc2239327c5edb3a432268e5831`)

> Disclaimer: Read-only market analytics software. No financial advice and no automated order execution.
