"""Watch-Only On-Chain ERC-20 USDC Payment Verifier (ZERO private keys)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import BaseModel

from poly_perp_radar.config import USDC_CONTRACTS, RevenueLabConfig

# keccak256("Transfer(address,address,uint256)")
ERC20_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
USDC_DECIMALS = 6

_ETH_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_TX_HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")

RpcCaller = Callable[[str, str, list[Any]], dict[str, Any]]


def normalize_eth_address(addr: str) -> str:
    """Validate and lowercase an EVM 0x address."""
    cleaned = str(addr or "").strip()
    if not _ETH_ADDR_RE.match(cleaned):
        raise ValueError(f"Invalid EVM address: '{addr}'")
    return cleaned.lower()


def is_valid_tx_hash(tx_hash: str) -> bool:
    return bool(_TX_HASH_RE.match(str(tx_hash or "").strip()))


def encode_address_topic(addr: str) -> str:
    """Left-pad a 20-byte EVM address into a 32-byte indexed log topic."""
    norm = normalize_eth_address(addr)
    return "0x" + ("0" * 24) + norm[2:]


def decode_address_from_topic(topic: str) -> str:
    """Extract the 20-byte EVM address from a 32-byte indexed log topic."""
    raw = str(topic or "").strip().lower()
    if not raw.startswith("0x") or len(raw) < 42:
        raise ValueError(f"Invalid indexed address topic: '{topic}'")
    return "0x" + raw[-40:]


class UsdcPaymentVerification(BaseModel):
    verified: bool
    chain: str
    tx_hash: str
    usdc_contract: str = ""
    expected_recipient: str = ""
    payer_address: str = ""
    amount_usdc: float = 0.0
    block_number: int | None = None
    confirmations: int = 0
    reason: str = ""


def _default_rpc_call(rpc_url: str, method: str, params: list[Any]) -> dict[str, Any]:
    with httpx.Client(timeout=15.0, headers={"Content-Type": "application/json"}) as client:
        resp = client.post(
            rpc_url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        resp.raise_for_status()
        return resp.json()


class WatchOnlyUsdcVerifier:
    """Verifies ERC-20 USDC Transfer receipts sent to a watch-only public payout address."""

    def __init__(
        self,
        config: RevenueLabConfig,
        rpc_caller: RpcCaller | None = None,
        min_confirmations: int = 1,
    ) -> None:
        self.config = config
        self._rpc_caller = rpc_caller or _default_rpc_call
        self.min_confirmations = max(0, int(min_confirmations))

    def verify_payment(
        self,
        chain: str,
        tx_hash: str,
        min_amount_usdc: float | None = None,
    ) -> UsdcPaymentVerification:
        c = str(chain or "").strip().lower()
        tx = str(tx_hash or "").strip().lower()
        required_usdc = (
            float(min_amount_usdc)
            if min_amount_usdc is not None
            else float(self.config.monthly_price_usdc)
        )

        if not self.config.payout_usdc_address:
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                reason="PAYOUT_USDC_ADDRESS is not configured on this server.",
            )
        try:
            recipient = normalize_eth_address(self.config.payout_usdc_address)
        except ValueError as exc:
            return UsdcPaymentVerification(
                verified=False, chain=c, tx_hash=tx, reason=f"Server payout address invalid: {exc}"
            )

        if c not in USDC_CONTRACTS:
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                expected_recipient=recipient,
                reason=f"Unsupported chain '{chain}'. Supported: {sorted(USDC_CONTRACTS)}",
            )

        if not is_valid_tx_hash(tx):
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                expected_recipient=recipient,
                reason="Invalid transaction hash format (expected 0x + 64 hex chars).",
            )

        usdc_contract = self.config.usdc_contract_for(c).lower()
        rpc_url = self.config.rpc_url_for(c)

        try:
            receipt_resp = self._rpc_caller(rpc_url, "eth_getTransactionReceipt", [tx])
        except (httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                usdc_contract=usdc_contract,
                expected_recipient=recipient,
                reason=f"RPC query failed: {exc}",
            )

        if receipt_resp.get("error"):
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                usdc_contract=usdc_contract,
                expected_recipient=recipient,
                reason=f"RPC error: {receipt_resp['error']}",
            )

        receipt = receipt_resp.get("result")
        if not isinstance(receipt, dict):
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                usdc_contract=usdc_contract,
                expected_recipient=recipient,
                reason="Transaction receipt not found (unconfirmed or wrong chain).",
            )

        if str(receipt.get("status", "")).lower() != "0x1":
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                usdc_contract=usdc_contract,
                expected_recipient=recipient,
                reason=f"Transaction reverted or failed (status={receipt.get('status')}).",
            )

        block_num: int | None = None
        confirmations = 1
        if receipt.get("blockNumber"):
            try:
                block_num = int(str(receipt["blockNumber"]), 16)
            except ValueError:
                block_num = None

        if block_num is not None and self.min_confirmations > 0:
            try:
                bn_resp = self._rpc_caller(rpc_url, "eth_blockNumber", [])
                if bn_resp and bn_resp.get("result"):
                    latest_block = int(str(bn_resp["result"]), 16)
                    confirmations = max(0, latest_block - block_num + 1)
            except (httpx.HTTPError, OSError, ValueError, KeyError, RuntimeError):
                confirmations = 1
            if confirmations < self.min_confirmations:
                return UsdcPaymentVerification(
                    verified=False,
                    chain=c,
                    tx_hash=tx,
                    usdc_contract=usdc_contract,
                    expected_recipient=recipient,
                    block_number=block_num,
                    confirmations=confirmations,
                    reason=(
                        f"Insufficient confirmations ({confirmations} < {self.min_confirmations})."
                    ),
                )

        # Decode all matching official USDC ERC-20 Transfer logs directed to expected_recipient
        total_raw_units = 0
        payer_address = ""
        for log in receipt.get("logs") or []:
            log_addr = str(log.get("address") or "").strip().lower()
            if log_addr != usdc_contract:
                continue
            topics = log.get("topics") or []
            if len(topics) < 3:
                continue
            if str(topics[0]).strip().lower() != ERC20_TRANSFER_TOPIC:
                continue
            try:
                to_addr = decode_address_from_topic(topics[2])
                from_addr = decode_address_from_topic(topics[1])
                raw_val = int(str(log.get("data") or "0x0"), 16)
            except ValueError:
                continue
            if to_addr == recipient and raw_val > 0:
                total_raw_units += raw_val
                if not payer_address:
                    payer_address = from_addr

        amount_usdc = round(total_raw_units / (10**USDC_DECIMALS), 6)
        if total_raw_units == 0:
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                usdc_contract=usdc_contract,
                expected_recipient=recipient,
                block_number=block_num,
                confirmations=confirmations,
                reason="No official USDC Transfer event to the configured payout address found in receipt.",
            )

        if amount_usdc + 1e-6 < required_usdc:
            return UsdcPaymentVerification(
                verified=False,
                chain=c,
                tx_hash=tx,
                usdc_contract=usdc_contract,
                expected_recipient=recipient,
                payer_address=payer_address,
                amount_usdc=amount_usdc,
                block_number=block_num,
                confirmations=confirmations,
                reason=(
                    f"Underpaid USDC transfer: received {amount_usdc:.6f} USDC, "
                    f"required >= {required_usdc:.2f} USDC."
                ),
            )

        return UsdcPaymentVerification(
            verified=True,
            chain=c,
            tx_hash=tx,
            usdc_contract=usdc_contract,
            expected_recipient=recipient,
            payer_address=payer_address,
            amount_usdc=amount_usdc,
            block_number=block_num,
            confirmations=confirmations,
            reason="Verified official on-chain USDC payment.",
        )
