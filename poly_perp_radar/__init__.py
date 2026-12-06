"""Track B: 24/7 Market Opportunity Scanner, Watch-Only USDC Billing & FastAPI Service."""

from poly_perp_radar.billing_store import (
    BillingStore,
    DuplicatePaymentError,
    SubscriptionRecord,
)
from poly_perp_radar.notifier import AlertNotifier, format_scan_alert
from poly_perp_radar.scanner import (
    evaluate_funding_carry,
    fetch_live_snapshot,
    run_full_scan,
    scan_polymarket_monotonicity,
    scan_polymarket_negrisk,
)
from poly_perp_radar.server import create_shovel_app
from poly_perp_radar.usdc_verifier import (
    ERC20_TRANSFER_TOPIC,
    UsdcPaymentVerification,
    WatchOnlyUsdcVerifier,
    encode_address_topic,
    normalize_eth_address,
)

__all__ = [
    "ERC20_TRANSFER_TOPIC",
    "AlertNotifier",
    "BillingStore",
    "DuplicatePaymentError",
    "SubscriptionRecord",
    "UsdcPaymentVerification",
    "WatchOnlyUsdcVerifier",
    "create_shovel_app",
    "encode_address_topic",
    "evaluate_funding_carry",
    "fetch_live_snapshot",
    "format_scan_alert",
    "normalize_eth_address",
    "run_full_scan",
    "scan_polymarket_monotonicity",
    "scan_polymarket_negrisk",
]
