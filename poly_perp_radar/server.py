"""Track B FastAPI Server: Watch-Only USDC Paywalled Market Alert & Scanner API."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

from poly_perp_radar.config import USDC_CONTRACTS, RevenueLabConfig, load_lab_config
from poly_perp_radar.billing_store import (
    BillingStore,
    DuplicatePaymentError,
    SubscriptionRecord,
)
from poly_perp_radar.notifier import AlertNotifier
from poly_perp_radar.scanner import run_full_scan
from poly_perp_radar.usdc_verifier import WatchOnlyUsdcVerifier


class VerifyUsdcRequest(BaseModel):
    chain: str = "base"
    tx_hash: str
    label: str = ""


def create_shovel_app(
    config: RevenueLabConfig | None = None,
    verifier: WatchOnlyUsdcVerifier | None = None,
    billing: BillingStore | None = None,
    scan_fn: Callable[[], dict[str, Any]] | None = None,
    enable_background_poll: bool = True,
) -> FastAPI:
    """Create the Track B FastAPI app with watch-only USDC subscription verification."""
    cfg = config or load_lab_config()
    cfg.ensure_data_dir()
    store = billing or BillingStore(cfg.data_dir / "revenue_lab.db")
    usdc_verifier = verifier or WatchOnlyUsdcVerifier(cfg)
    notifier = AlertNotifier(cfg)
    do_scan = scan_fn or (lambda: run_full_scan(hurdle_apr_pct=cfg.hurdle_apr_pct))

    async def _poll_loop() -> None:
        while True:
            try:
                report = await asyncio.to_thread(do_scan)
                store.save_scan(report)
                await asyncio.to_thread(notifier.notify_if_actionable, report)
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning("Background Track B poll error: %s", exc)
            await asyncio.sleep(max(30, cfg.poll_interval_sec))

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        task: asyncio.Task[None] | None = None
        if enable_background_poll:
            task = asyncio.create_task(_poll_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title="Poly-Perp Radar - Track B Shovel API",
        version="1.0.0",
        description="Read-only Polymarket & Crypto Funding Scanner with Watch-Only On-Chain USDC Billing.",
        lifespan=lifespan,
    )

    def _require_subscriber(x_api_key: str | None) -> SubscriptionRecord:
        if not x_api_key:
            raise HTTPException(
                status_code=401,
                detail="Missing X-API-Key header. Subscribe via POST /subscribe/verify-usdc.",
            )
        sub = store.validate_api_key(x_api_key)
        if sub is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired X-API-Key.",
            )
        return sub

    @app.get("/health")
    def health() -> dict[str, Any]:
        latest = store.latest_scan()
        return {
            "status": "ok",
            "watch_only_mode": True,
            "private_keys_loaded": False,
            "payout_configured": bool(cfg.payout_usdc_address),
            "default_chain": cfg.default_chain,
            "latest_scan_utc": latest.get("captured_at_utc") if latest else None,
            "billing": store.revenue_summary(),
        }

    @app.get("/pricing")
    def pricing() -> dict[str, Any]:
        return {
            "product": "NOUS Shovel Pro - 24/7 Polymarket & Cross-Venue Perp Funding API",
            "monthly_price_usdc": cfg.monthly_price_usdc,
            "payout_usdc_address": cfg.payout_usdc_address
            or "NOT_CONFIGURED (set PAYOUT_USDC_ADDRESS in .env)",
            "default_chain": cfg.default_chain,
            "supported_chains": {
                chain: {"usdc_contract": info["usdc"]} for chain, info in USDC_CONTRACTS.items()
            },
            "how_to_subscribe": (
                f"1) Transfer >= {cfg.monthly_price_usdc:.2f} native USDC on Base/Arbitrum/Polygon/Ethereum "
                "to payout_usdc_address. "
                "2) POST /subscribe/verify-usdc with {\"chain\": \"base\", \"tx_hash\": \"0x...\"}. "
                "3) Pass the returned api_key in header X-API-Key on GET /api/v1/scan/live."
            ),
        }

    @app.get("/alerts/free")
    def free_alerts(refresh: bool = False) -> dict[str, Any]:
        report = store.latest_scan()
        if report is None or refresh:
            report = do_scan()
            store.save_scan(report)
        return {
            "tier": "free_preview",
            "captured_at_utc": report.get("captured_at_utc"),
            "hurdle_apr_pct": report.get("hurdle_apr_pct"),
            "summary": report.get("summary"),
            "negrisk_top_traps": (report.get("negrisk_top_traps") or [])[:3],
            "defillama_usdc_benchmark": report.get("defillama_usdc_benchmark") or {},
            "upgrade_notice": (
                "Full cross-venue perp spreads, executable monotonicity legs, and live refresh "
                "are unlocked via GET /api/v1/scan/live with an X-API-Key."
            ),
        }

    @app.post("/subscribe/verify-usdc")
    def subscribe_verify_usdc(req: VerifyUsdcRequest) -> dict[str, Any]:
        result = usdc_verifier.verify_payment(
            chain=req.chain,
            tx_hash=req.tx_hash,
            min_amount_usdc=cfg.monthly_price_usdc,
        )
        if not result.verified:
            raise HTTPException(
                status_code=402,
                detail={
                    "verified": False,
                    "reason": result.reason,
                    "expected_min_usdc": cfg.monthly_price_usdc,
                    "chain": result.chain,
                },
            )
        try:
            sub = store.record_payment(
                chain=result.chain,
                tx_hash=result.tx_hash,
                payer_address=result.payer_address,
                amount_usdc=result.amount_usdc,
                label=req.label,
            )
        except DuplicatePaymentError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            "verified": True,
            "api_key": sub.api_key,
            "plan": sub.plan,
            "chain": sub.chain,
            "tx_hash": sub.tx_hash,
            "payer_address": sub.payer_address,
            "amount_usdc": sub.amount_usdc,
            "expires_at": sub.expires_at,
        }

    @app.get("/api/v1/scan/live")
    def pro_scan_live(
        refresh: bool = True,
        x_api_key: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        sub = _require_subscriber(x_api_key)
        report = store.latest_scan()
        if report is None or refresh:
            report = do_scan()
            store.save_scan(report)
        return {
            "tier": sub.plan,
            "subscriber_expires_at": sub.expires_at,
            "report": report,
        }

    @app.get("/api/v1/status")
    def pro_status(x_api_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
        sub = _require_subscriber(x_api_key)
        return {
            "plan": sub.plan,
            "chain": sub.chain,
            "payer_address": sub.payer_address,
            "expires_at": sub.expires_at,
            "billing_stats": store.revenue_summary(),
        }

    return app
