"""Standalone unit & API verification for Poly-Perp Radar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from poly_perp_radar.billing_store import BillingStore
from poly_perp_radar.config import USDC_CONTRACTS, RevenueLabConfig
from poly_perp_radar.scanner import (
    evaluate_funding_carry,
    scan_polymarket_monotonicity,
    scan_polymarket_negrisk,
)
from poly_perp_radar.server import create_shovel_app
from poly_perp_radar.usdc_verifier import (
    ERC20_TRANSFER_TOPIC,
    WatchOnlyUsdcVerifier,
    encode_address_topic,
)

PAYOUT = "0xA16Ca33Da638A281973C44dF45ceE51b478291e1"
PAYER = "0x2222222222222222222222222222222222222222"
TX_OK = "0x" + "1" * 64


def test_scanner_and_usdc_paywall(tmp_path: Path) -> None:
    soon = (datetime.now(UTC) + timedelta(days=10)).isoformat()
    neg = scan_polymarket_negrisk(
        [{"title": "Short Event", "n_outcomes": 2, "sum_yes_ask": 0.96, "endDate": soon}],
        hurdle_apr_pct=7.0,
    )
    assert neg[0]["passes_hurdle"] is True

    mono = scan_polymarket_monotonicity(
        {
            "BTC Ladder": {
                "markets": [
                    {"question": "Will BTC reach $100k?", "bestBid": 0.40, "bestAsk": 0.42, "endDate": "2026-12-31"},
                    {"question": "Will BTC reach $120k?", "bestBid": 0.50, "bestAsk": 0.52, "endDate": "2026-12-31"},
                ]
            }
        }
    )
    assert len(mono[0]["violations"]) == 1

    fund = evaluate_funding_carry(
        [{"instId": "DOGE-USDT-SWAP", "ann_30d_apr_pct": 2.5, "neg_periods_pct": 30.0}],
        [{"coin": "DOGE", "ann_apr_pct": -18.0, "oi_musd": 20.0}],
        hurdle_apr_pct=7.0,
    )
    assert fund["cross_venue_perp_spreads"][0]["passes_hurdle"] is True

    usdc = USDC_CONTRACTS["base"]["usdc"]
    def mock_rpc(_url: str, method: str, _params: list) -> dict:
        if method == "eth_blockNumber":
            return {"jsonrpc": "2.0", "id": 1, "result": "0x200"}
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "status": "0x1",
                "blockNumber": "0x1f0",
                "logs": [{
                    "address": usdc,
                    "topics": [ERC20_TRANSFER_TOPIC, encode_address_topic(PAYER), encode_address_topic(PAYOUT)],
                    "data": hex(29_000_000),
                }],
            },
        }

    cfg = RevenueLabConfig(data_dir=tmp_path, payout_usdc_address=PAYOUT, monthly_price_usdc=29.0)
    app = create_shovel_app(
        config=cfg,
        verifier=WatchOnlyUsdcVerifier(cfg, rpc_caller=mock_rpc),
        billing=BillingStore(tmp_path / "b.db"),
        scan_fn=lambda: {"captured_at_utc": "2026-12-06T00:00:00Z", "hurdle_apr_pct": 7.0, "summary": {}},
        enable_background_poll=False,
    )
    with TestClient(app) as tc:
        assert tc.get("/health").json()["private_keys_loaded"] is False
        assert tc.get("/api/v1/scan/live").status_code == 401
        r = tc.post("/subscribe/verify-usdc", json={"chain": "base", "tx_hash": TX_OK})
        assert r.status_code == 200
        key = r.json()["api_key"]
        assert tc.post("/subscribe/verify-usdc", json={"chain": "base", "tx_hash": TX_OK}).status_code == 409
        assert tc.get("/api/v1/scan/live", headers={"X-API-Key": key}).status_code == 200
