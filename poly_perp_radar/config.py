"""Safe Watch-Only Configuration for Poly-Perp Radar.

SECURITY INVARIANT: This module NEVER loads, generates, or stores any wallet private key
or seed phrase. On-chain USDC payment verification uses ONLY your public `0x...` address
and public JSON-RPC endpoints (`eth_getTransactionReceipt`).
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Official native USDC ERC-20 contracts (6 decimals)
USDC_CONTRACTS: dict[str, dict[str, str]] = {
    "base": {
        "usdc": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
        "rpc": "https://mainnet.base.org",
    },
    "arbitrum": {
        "usdc": "0xaf88d065e77c8cc2239327c5edb3a432268e5831",
        "rpc": "https://arb1.arbitrum.io/rpc",
    },
    "polygon": {
        "usdc": "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",
        "rpc": "https://polygon-rpc.com",
    },
    "ethereum": {
        "usdc": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
        "rpc": "https://ethereum-rpc.publicnode.com",
    },
}


class RevenueLabConfig(BaseModel):
    """Watch-only config loaded from environment / .env."""

    data_dir: Path = Field(default_factory=lambda: Path(".nous_data/revenue_lab"))
    payout_usdc_address: str = ""  # Public 0x... watch-only receiving address (NO PRIVATE KEY!)
    default_chain: str = "base"
    monthly_price_usdc: float = 29.0
    hurdle_apr_pct: float = 7.0
    poll_interval_sec: int = 300
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    webhook_url: str = ""
    rpc_overrides: dict[str, str] = Field(default_factory=dict)

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir

    def rpc_url_for(self, chain: str) -> str:
        c = chain.lower().strip()
        if self.rpc_overrides.get(c):
            return self.rpc_overrides[c]
        if c not in USDC_CONTRACTS:
            raise ValueError(f"Unsupported chain '{chain}'. Supported: {sorted(USDC_CONTRACTS)}")
        return USDC_CONTRACTS[c]["rpc"]

    def usdc_contract_for(self, chain: str) -> str:
        c = chain.lower().strip()
        if c not in USDC_CONTRACTS:
            raise ValueError(f"Unsupported chain '{chain}'. Supported: {sorted(USDC_CONTRACTS)}")
        return USDC_CONTRACTS[c]["usdc"]


def load_lab_config(env_file: str | Path | None = None) -> RevenueLabConfig:
    if env_file:
        load_dotenv(env_file, override=False)
    else:
        load_dotenv(override=False)

    rpc_overrides = {
        chain: os.getenv(f"RPC_URL_{chain.upper()}", "").strip()
        for chain in USDC_CONTRACTS
        if os.getenv(f"RPC_URL_{chain.upper()}", "").strip()
    }
    return RevenueLabConfig(
        data_dir=Path(os.getenv("REVENUE_LAB_DATA_DIR", ".nous_data/revenue_lab")),
        payout_usdc_address=os.getenv("PAYOUT_USDC_ADDRESS", "").strip(),
        default_chain=os.getenv("PAYOUT_CHAIN", "base").strip().lower(),
        monthly_price_usdc=float(os.getenv("SHOVEL_MONTHLY_USDC", "29.0")),
        hurdle_apr_pct=float(os.getenv("HURDLE_APR_PCT", "7.0")),
        poll_interval_sec=int(os.getenv("SCAN_POLL_INTERVAL_SEC", "300")),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        webhook_url=os.getenv("ALERT_WEBHOOK_URL", "").strip(),
        rpc_overrides=rpc_overrides,
    )
