"""Telegram & Webhook Alert Dispatcher for Track B Live Scan Findings."""

from __future__ import annotations

from typing import Any

import httpx

from poly_perp_radar.config import RevenueLabConfig


def format_scan_alert(report: dict[str, Any]) -> str | None:
    """Build a concise alert message if any executable/hurdle-beating signal exists."""
    neg = report.get("negrisk_passing_hurdle") or []
    mono = report.get("monotonicity_violations") or []
    cross = [
        c
        for c in (report.get("funding_carry") or {}).get("cross_venue_perp_spreads") or []
        if c.get("passes_hurdle")
    ]
    if not neg and not mono and not cross:
        return None

    lines = [f"[NOUS RevenueLab Alert] {report.get('captured_at_utc', '')}"]
    if neg:
        lines.append(f"NegRisk > Hurdle ({len(neg)}):")
        for item in neg[:3]:
            lines.append(
                f"  - {item['title']}: net_apr={item['net_apr_pct']}% (ask_sum={item['ask_sum']}, {item['days_to_expiry']}d)"
            )
    if mono:
        lines.append(f"Polymarket Monotonicity Violations ({len(mono)} events):")
        for ev in mono[:3]:
            v = ev["violations"][0]
            lines.append(
                f"  - {ev['event']} [{v['kind']}]: net_edge={v['net_edge']} (buy_ask={v['buy_ask']}, sell_bid={v['sell_bid']})"
            )
    if cross:
        lines.append(f"Cross-Venue Perp Funding Spreads > Hurdle ({len(cross)}):")
        for c in cross[:3]:
            lines.append(
                f"  - {c['coin']} {c['direction']}: net_spread={c['net_spread_apr_pct']}% (OKX={c['okx_30d_apr_pct']}%, HL={c['hl_spot_apr_pct']}%)"
            )
    return "\n".join(lines)


class AlertNotifier:
    """Sends alerts to Telegram and/or Webhook; degrades safely to dry-run when unconfigured."""

    def __init__(self, config: RevenueLabConfig) -> None:
        self.config = config

    def notify_if_actionable(self, report: dict[str, Any]) -> dict[str, Any]:
        msg = format_scan_alert(report)
        if not msg:
            return {"sent": False, "reason": "no_actionable_alerts"}

        sent_channels: list[str] = []
        errors: list[str] = []

        if self.config.telegram_bot_token and self.config.telegram_chat_id:
            try:
                with httpx.Client(timeout=10.0) as client:
                    r = client.post(
                        f"https://api.telegram.org/bot{self.config.telegram_bot_token}/sendMessage",
                        json={"chat_id": self.config.telegram_chat_id, "text": msg},
                    )
                    if r.status_code == 200:
                        sent_channels.append("telegram")
                    else:
                        errors.append(f"telegram: HTTP {r.status_code}")
            except (httpx.HTTPError, OSError) as exc:
                errors.append(f"telegram: {exc}")

        if self.config.webhook_url:
            try:
                with httpx.Client(timeout=10.0) as client:
                    r = client.post(self.config.webhook_url, json={"text": msg, "report": report})
                    if 200 <= r.status_code < 300:
                        sent_channels.append("webhook")
                    else:
                        errors.append(f"webhook: HTTP {r.status_code}")
            except (httpx.HTTPError, OSError) as exc:
                errors.append(f"webhook: {exc}")

        if not sent_channels and not errors:
            return {"sent": False, "mode": "dry_run", "preview": msg}

        return {"sent": bool(sent_channels), "channels": sent_channels, "errors": errors, "preview": msg}
