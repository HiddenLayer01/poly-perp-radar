"""100% Read-Only Live Scanner: Polymarket NegRisk/Monotonicity + OKX/Hyperliquid Funding + DeFi Benchmark."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from statistics import median
from typing import Any

import httpx

_PRICE_RE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)([kKmM])?")
_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_DATE_RE = re.compile(
    r"(?:by|in|through|before)\s+(january|february|march|april|may|june|july|august|september|october|november|december)"
    r"(?:\s+(\d{1,2}))?(?:,?\s*(\d{4}))?",
    re.IGNORECASE,
)

OKX_SCAN_SYMBOLS: tuple[str, ...] = (
    "BTC-USDT-SWAP",
    "ETH-USDT-SWAP",
    "SOL-USDT-SWAP",
    "DOGE-USDT-SWAP",
    "XRP-USDT-SWAP",
    "AVAX-USDT-SWAP",
    "SUI-USDT-SWAP",
    "ARB-USDT-SWAP",
)


def _parse_dt(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_str))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def scan_polymarket_negrisk(
    events: list[dict[str, Any]],
    hurdle_apr_pct: float = 7.0,
    est_multi_leg_slippage_bps: float = 5.0,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Evaluate Polymarket NegRisk baskets with lockup-adjusted APR and multi-leg slippage filter."""
    now_dt = now or datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    for ev in events or []:
        n_out = int(ev.get("n_outcomes") or len(ev.get("markets") or []))
        ask_sum = ev.get("sum_yes_ask")
        if ask_sum is None:
            mkts = ev.get("markets") or []
            asks = [float(m["bestAsk"]) for m in mkts if m.get("bestAsk") is not None]
            if len(asks) != n_out or not asks:
                continue
            ask_sum = sum(asks)
        ask_sum = float(ask_sum)
        end_dt = _parse_dt(ev.get("endDate"))
        days = (end_dt - now_dt).total_seconds() / 86400.0 if end_dt else None
        slip_drag = (n_out * est_multi_leg_slippage_bps) / 10000.0
        gross_edge = 1.0 - ask_sum
        net_edge = gross_edge - slip_drag
        gross_apr = (
            ((gross_edge / ask_sum) * (365.0 / days) * 100.0)
            if (days is not None and days > 0.5 and ask_sum > 0)
            else None
        )
        net_apr = (
            ((net_edge / ask_sum) * (365.0 / days) * 100.0)
            if (days is not None and days > 0.5 and ask_sum > 0)
            else None
        )
        passes = bool(net_edge > 0 and net_apr is not None and net_apr >= hurdle_apr_pct)
        trap_warning: str | None = None
        if gross_edge > 0 and not passes:
            trap_warning = "LONG_LOCKUP_LOW_APR_TRAP"
        elif n_out >= 15 and gross_edge > 0:
            trap_warning = "UNEXHAUSTED_CANDIDATE_RISK"
        rows.append(
            {
                "title": ev.get("title", ""),
                "n_outcomes": n_out,
                "ask_sum": round(ask_sum, 5),
                "gross_edge": round(gross_edge, 5),
                "est_slippage_drag": round(slip_drag, 5),
                "net_edge": round(net_edge, 5),
                "days_to_expiry": round(days, 1) if days is not None else None,
                "gross_apr_pct": round(gross_apr, 2) if gross_apr is not None else None,
                "net_apr_pct": round(net_apr, 2) if net_apr is not None else None,
                "excess_vs_hurdle_pct": round(net_apr - hurdle_apr_pct, 2)
                if net_apr is not None
                else None,
                "passes_hurdle": passes,
                "trap_warning": trap_warning,
            }
        )
    rows.sort(key=lambda r: (r["net_apr_pct"] is None, -(r["net_apr_pct"] or -1e9)))
    return rows


def _extract_price_and_dir(question: str) -> tuple[float | None, str]:
    q = str(question or "")
    low = q.lower()
    direction = "dip" if any(k in low for k in ("dip", "drop", "below", "under", "fall")) else "reach"
    m = _PRICE_RE.search(q)
    if not m:
        return None, direction
    val = float(m.group(1).replace(",", ""))
    suf = (m.group(2) or "").lower()
    if suf == "k":
        val *= 1_000.0
    elif suf == "m":
        val *= 1_000_000.0
    return val, direction


def _extract_deadline_key(market: dict[str, Any]) -> float | None:
    m = _DATE_RE.search(str(market.get("question") or ""))
    if m:
        mon = _MONTHS[m.group(1).lower()]
        day = int(m.group(2)) if m.group(2) else 28
        yr = int(m.group(3)) if m.group(3) else 2026
        return datetime(yr, mon, min(day, 28), tzinfo=UTC).timestamp()
    dt = _parse_dt(market.get("endDate"))
    return dt.timestamp() if dt is not None else None


def scan_polymarket_monotonicity(
    ladders: dict[str, dict[str, Any]],
    slippage_bps: float = 10.0,
) -> list[dict[str, Any]]:
    """Detect executable logical monotonicity violations (price ladders & date ladders)."""
    findings: list[dict[str, Any]] = []
    slip = 2.0 * slippage_bps / 10000.0

    for event_title, info in (ladders or {}).items():
        mkts = info.get("markets") or []
        violations: list[dict[str, Any]] = []

        # 1. Price-threshold ladders (separate 'reach/above' vs 'dip/below')
        price_items = []
        for m in mkts:
            val, direction = _extract_price_and_dir(m.get("question", ""))
            if val is not None and m.get("bestBid") is not None and m.get("bestAsk") is not None:
                price_items.append(
                    {
                        "q": m.get("question", ""),
                        "val": val,
                        "dir": direction,
                        "bid": float(m["bestBid"]),
                        "ask": float(m["bestAsk"]),
                        "end": str(m.get("endDate") or "")[:10],
                    }
                )
        for a in price_items:
            for b in price_items:
                if a["dir"] != b["dir"] or (a["end"] and b["end"] and a["end"] != b["end"]):
                    continue
                if a["dir"] == "reach" and a["val"] < b["val"]:
                    gross = b["bid"] - a["ask"]
                    net = gross - slip
                    if net > 0:
                        violations.append(
                            {
                                "kind": "price_reach_monotonicity",
                                "buy_yes": a["q"],
                                "buy_ask": a["ask"],
                                "sell_yes": b["q"],
                                "sell_bid": b["bid"],
                                "gross_edge": round(gross, 5),
                                "net_edge": round(net, 5),
                            }
                        )
                elif a["dir"] == "dip" and a["val"] < b["val"]:
                    gross = a["bid"] - b["ask"]
                    net = gross - slip
                    if net > 0:
                        violations.append(
                            {
                                "kind": "price_dip_monotonicity",
                                "buy_yes": b["q"],
                                "buy_ask": b["ask"],
                                "sell_yes": a["q"],
                                "sell_bid": a["bid"],
                                "gross_edge": round(gross, 5),
                                "net_edge": round(net, 5),
                            }
                        )

        # 2. Pure date ladders: require Jaccard stem overlap >= 0.75 on cumulative deadlines
        if not price_items and len(mkts) >= 2:
            low_t = event_title.lower()
            if "continues" not in low_t and "remains" not in low_t:
                date_items = []
                for m in mkts:
                    q_text = str(m.get("question") or "")
                    if not re.search(r"\b(?:by|before|in\s+20\d\d)\b", q_text, re.IGNORECASE):
                        continue
                    dk = _extract_deadline_key(m)
                    if dk is not None and m.get("bestBid") is not None and m.get("bestAsk") is not None:
                        stem = re.sub(r"\b(?:by|before|in)\b.*$", "", q_text.lower()).strip()
                        tokens = set(re.findall(r"[a-z0-9]+", stem))
                        date_items.append(
                            {
                                "q": q_text,
                                "ts": dk,
                                "tokens": tokens,
                                "bid": float(m["bestBid"]),
                                "ask": float(m["bestAsk"]),
                            }
                        )
                for early in date_items:
                    for late in date_items:
                        union = early["tokens"] | late["tokens"]
                        jaccard = (len(early["tokens"] & late["tokens"]) / len(union)) if union else 0.0
                        if jaccard >= 0.75 and early["ts"] + 86400 < late["ts"]:
                            gross = early["bid"] - late["ask"]
                            net = gross - slip
                            if net > 0:
                                violations.append(
                                    {
                                        "kind": "date_cumulative_monotonicity",
                                        "buy_yes": late["q"],
                                        "buy_ask": late["ask"],
                                        "sell_yes": early["q"],
                                        "sell_bid": early["bid"],
                                        "gross_edge": round(gross, 5),
                                        "net_edge": round(net, 5),
                                    }
                                )

        findings.append({"event": event_title, "n_markets": len(mkts), "violations": violations})
    return findings


def evaluate_funding_carry(
    okx_rows: list[dict[str, Any]],
    hl_rows: list[dict[str, Any]],
    maker_fee_bps: float = 2.0,
    collateral_mult: float = 2.0,
    hurdle_apr_pct: float = 7.0,
    holding_days: float = 30.0,
) -> dict[str, Any]:
    """Compute realistic 2x-collateral net-of-fee Spot-Perp carry + Cross-Venue Perp-Perp spreads."""
    fee_drag_apr = (4.0 * maker_fee_bps / 10000.0) * (365.0 / max(1.0, holding_days)) * 100.0
    okx_eval: list[dict[str, Any]] = []
    okx_by_coin: dict[str, float] = {}
    for r in okx_rows or []:
        gross = float(r.get("ann_30d_apr_pct") or 0.0)
        net = gross / collateral_mult - fee_drag_apr
        coin = str(r.get("instId", "")).split("-")[0].upper()
        okx_by_coin[coin] = gross
        okx_eval.append(
            {
                "instId": r.get("instId"),
                "coin": coin,
                "gross_30d_apr_pct": round(gross, 2),
                "net_apr_pct": round(net, 2),
                "neg_periods_pct": r.get("neg_periods_pct"),
                "passes_hurdle": net >= hurdle_apr_pct,
            }
        )
    okx_eval.sort(key=lambda x: -x["net_apr_pct"])

    hl_eval: list[dict[str, Any]] = []
    cross_venue: list[dict[str, Any]] = []
    for r in hl_rows or []:
        if "error" in r:
            continue
        coin = str(r.get("coin", "")).upper()
        ann = float(r.get("ann_apr_pct") or 0.0)
        hl_eval.append(
            {
                "coin": coin,
                "ann_apr_pct": round(ann, 2),
                "oi_musd": r.get("oi_musd"),
                "high_neg_funding_warning": ann < -100.0,
                "spot_short_borrow_required": ann < 0.0,
            }
        )
        if coin in okx_by_coin:
            spread = abs(ann - okx_by_coin[coin])
            net_spread = spread / collateral_mult - fee_drag_apr
            direction = (
                f"SHORT_HL_LONG_OKX ({coin})"
                if ann > okx_by_coin[coin]
                else f"SHORT_OKX_LONG_HL ({coin})"
            )
            cross_venue.append(
                {
                    "coin": coin,
                    "direction": direction,
                    "okx_30d_apr_pct": round(okx_by_coin[coin], 2),
                    "hl_spot_apr_pct": round(ann, 2),
                    "gross_spread_apr_pct": round(spread, 2),
                    "net_spread_apr_pct": round(net_spread, 2),
                    "passes_hurdle": net_spread >= hurdle_apr_pct,
                }
            )
    cross_venue.sort(key=lambda x: -x["net_spread_apr_pct"])
    return {
        "hurdle_apr_pct": hurdle_apr_pct,
        "collateral_mult": collateral_mult,
        "fee_drag_apr_pct": round(fee_drag_apr, 3),
        "okx_spot_perp_carry": okx_eval,
        "hyperliquid_alerts": hl_eval,
        "cross_venue_perp_spreads": cross_venue,
    }


def _fetch_defillama_usdc_benchmark(client: httpx.Client) -> dict[str, Any]:
    """Fetch top audited >=$100M TVL USDC pools from DeFiLlama as an honest hurdle benchmark."""
    r = client.get("https://yields.llama.fi/pools")
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}", "top_pools": []}
    data = r.json().get("data") or []
    candidates = []
    for p in data:
        if not p.get("stablecoin"):
            continue
        sym = str(p.get("symbol") or "").upper()
        tvl = float(p.get("tvlUsd") or 0.0)
        apy = float(p.get("apy") or 0.0)
        if "USDC" in sym and tvl >= 100_000_000 and 0.5 <= apy <= 30.0:
            candidates.append(
                {
                    "project": p.get("project"),
                    "chain": p.get("chain"),
                    "symbol": sym,
                    "tvl_musd": round(tvl / 1e6, 1),
                    "apy_pct": round(apy, 2),
                }
            )
    candidates.sort(key=lambda x: -x["apy_pct"])
    top = candidates[:6]
    med = round(median([x["apy_pct"] for x in top]), 2) if top else None
    return {"median_top_usdc_apy_pct": med, "top_pools": top}


def fetch_live_snapshot(
    limit_events: int = 60,
    include_defillama: bool = True,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Fetch a fresh read-only snapshot from Polymarket Gamma, OKX, Hyperliquid, and DeFiLlama."""
    errors: list[str] = []
    negrisk: list[dict[str, Any]] = []
    ladders: dict[str, dict[str, Any]] = {}
    okx_rows: list[dict[str, Any]] = []
    hl_rows: list[dict[str, Any]] = []
    defi_bench: dict[str, Any] = {"median_top_usdc_apy_pct": None, "top_pools": []}

    with httpx.Client(
        timeout=timeout_sec,
        follow_redirects=True,
        headers={"User-Agent": "PolyPerpRadar/1.0"},
    ) as client:
        # 1. Polymarket Gamma public active events
        try:
            r_ev = client.get(
                "https://gamma-api.polymarket.com/events"
                f"?active=true&closed=false&order=volume24hr&ascending=false&limit={limit_events}"
            )
            if r_ev.status_code == 200:
                for ev in r_ev.json() or []:
                    mkts = [
                        m for m in (ev.get("markets") or []) if m.get("active") and not m.get("closed")
                    ]
                    if ev.get("negRisk") and len(mkts) >= 2:
                        asks = [float(m["bestAsk"]) for m in mkts if m.get("bestAsk") is not None]
                        negrisk.append(
                            {
                                "title": ev.get("title"),
                                "n_outcomes": len(mkts),
                                "sum_yes_ask": round(sum(asks), 5) if len(asks) == len(mkts) else None,
                                "endDate": ev.get("endDate"),
                                "markets": mkts[:12],
                            }
                        )
                    elif len(mkts) >= 2:
                        ladders[str(ev.get("title"))] = {"markets": mkts}
            else:
                errors.append(f"polymarket_gamma: HTTP {r_ev.status_code}")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"polymarket_gamma: {exc}")

        # 2. OKX 30-day realized funding history (8-hour intervals -> 90 samples)
        for sym in OKX_SCAN_SYMBOLS:
            try:
                rh = client.get(
                    f"https://www.okx.com/api/v5/public/funding-rate-history?instId={sym}&limit=90"
                )
                if rh.status_code == 200:
                    hist = rh.json().get("data") or []
                    rates = [float(x["realizedRate"]) for x in hist if x.get("realizedRate")]
                    if rates:
                        avg = sum(rates) / len(rates)
                        okx_rows.append(
                            {
                                "instId": sym,
                                "ann_30d_apr_pct": round(avg * 3 * 365 * 100.0, 2),
                                "neg_periods_pct": round(
                                    sum(1 for x in rates if x < 0) / len(rates) * 100.0, 1
                                ),
                            }
                        )
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"okx_{sym}: {exc}")

        # 3. Hyperliquid live hourly funding + open interest
        try:
            r_hl = client.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"})
            if r_hl.status_code == 200:
                payload = r_hl.json()
                if isinstance(payload, list) and len(payload) >= 2:
                    universe = payload[0].get("universe") or []
                    ctxs = payload[1] or []
                    hl_candidates = []
                    for meta, ctx in zip(universe, ctxs, strict=False):
                        coin = str(meta.get("name", "")).upper()
                        try:
                            funding_hr = float(ctx.get("funding") or 0.0)
                            oi_usd = float(ctx.get("openInterest") or 0.0) * float(
                                ctx.get("markPx") or 0.0
                            )
                        except (TypeError, ValueError):
                            continue
                        hl_candidates.append(
                            {
                                "coin": coin,
                                "ann_apr_pct": round(funding_hr * 24.0 * 365.0 * 100.0, 2),
                                "oi_musd": round(oi_usd / 1e6, 2),
                            }
                        )
                    hl_candidates.sort(key=lambda x: -(x["oi_musd"] or 0.0))
                    hl_rows = hl_candidates[:25]
            else:
                errors.append(f"hyperliquid: HTTP {r_hl.status_code}")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"hyperliquid: {exc}")

        # 4. DeFiLlama USDC benchmark
        if include_defillama:
            try:
                defi_bench = _fetch_defillama_usdc_benchmark(client)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"defillama: {exc}")

    return {
        "captured_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "polymarket": {"negrisk_events": negrisk, "multi_market_non_negrisk": ladders},
        "crypto_okx_funding_30d": okx_rows,
        "crypto_hyperliquid_top_oi": hl_rows,
        "defillama_usdc_benchmark": defi_bench,
        "errors": errors,
    }


def run_full_scan(
    snapshot: dict[str, Any] | None = None,
    hurdle_apr_pct: float = 7.0,
    limit_events: int = 60,
    include_defillama: bool = True,
) -> dict[str, Any]:
    """Run all Track B detectors over a provided snapshot or fresh live public APIs."""
    snap = (
        snapshot
        if snapshot is not None
        else fetch_live_snapshot(limit_events=limit_events, include_defillama=include_defillama)
    )
    pm = snap.get("polymarket") or {}
    negrisk_all = scan_polymarket_negrisk(
        pm.get("negrisk_events") or [], hurdle_apr_pct=hurdle_apr_pct
    )
    mono_all = scan_polymarket_monotonicity(pm.get("multi_market_non_negrisk") or {})
    mono_viols = [m for m in mono_all if m["violations"]]
    funding = evaluate_funding_carry(
        snap.get("crypto_okx_funding_30d") or [],
        snap.get("crypto_hyperliquid_top_oi") or [],
        hurdle_apr_pct=hurdle_apr_pct,
    )
    negrisk_pass = [r for r in negrisk_all if r["passes_hurdle"]]
    negrisk_traps = [r for r in negrisk_all if r["trap_warning"]][:5]
    cross_pass = [c for c in funding["cross_venue_perp_spreads"] if c["passes_hurdle"]]

    return {
        "captured_at_utc": snap.get("captured_at_utc")
        or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hurdle_apr_pct": hurdle_apr_pct,
        "summary": {
            "negrisk_scanned": len(negrisk_all),
            "negrisk_passing_hurdle": len(negrisk_pass),
            "ladders_scanned": len(mono_all),
            "monotonicity_violations": sum(len(m["violations"]) for m in mono_viols),
            "cross_venue_passing_hurdle": len(cross_pass),
            "defi_benchmark_median_apy_pct": (snap.get("defillama_usdc_benchmark") or {}).get(
                "median_top_usdc_apy_pct"
            ),
        },
        "negrisk_passing_hurdle": negrisk_pass,
        "negrisk_top_traps": negrisk_traps,
        "monotonicity_violations": mono_viols,
        "funding_carry": funding,
        "defillama_usdc_benchmark": snap.get("defillama_usdc_benchmark") or {},
        "errors": snap.get("errors") or [],
    }
