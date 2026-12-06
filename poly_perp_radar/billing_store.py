"""Thread-Safe SQLite Billing & Scan History Store with Strict Tx-Hash Anti-Replay."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel


class DuplicatePaymentError(RuntimeError):
    """Raised when an on-chain (chain, tx_hash) pair has already been redeemed."""


class SubscriptionRecord(BaseModel):
    chain: str
    tx_hash: str
    payer_address: str
    amount_usdc: float
    api_key: str
    plan: str
    label: str = ""
    expires_at: str
    created_at: str


class BillingStore:
    """SQLite persistence for verified USDC payments, API keys, and scan history."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS verified_payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chain TEXT NOT NULL,
                    tx_hash TEXT NOT NULL,
                    payer_address TEXT NOT NULL,
                    amount_usdc REAL NOT NULL,
                    api_key TEXT NOT NULL UNIQUE,
                    plan TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(chain, tx_hash)
                );

                CREATE TABLE IF NOT EXISTS scan_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at_utc TEXT NOT NULL,
                    negrisk_alerts INTEGER NOT NULL,
                    monotonicity_alerts INTEGER NOT NULL,
                    cross_venue_alerts INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def record_payment(
        self,
        chain: str,
        tx_hash: str,
        payer_address: str,
        amount_usdc: float,
        plan: str = "pro_monthly",
        label: str = "",
        days_valid: int = 30,
    ) -> SubscriptionRecord:
        now = datetime.now(UTC)
        created_at = now.isoformat()
        expires_at = (now + timedelta(days=days_valid)).isoformat()
        api_key = f"nrl_{secrets.token_urlsafe(24)}"
        c = chain.strip().lower()
        tx = tx_hash.strip().lower()

        with self._lock, self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO verified_payments
                        (chain, tx_hash, payer_address, amount_usdc, api_key, plan, label, expires_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (c, tx, payer_address.lower(), float(amount_usdc), api_key, plan, label, expires_at, created_at),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicatePaymentError(
                    f"Transaction {tx} on {c} has already been redeemed."
                ) from exc

        return SubscriptionRecord(
            chain=c,
            tx_hash=tx,
            payer_address=payer_address.lower(),
            amount_usdc=float(amount_usdc),
            api_key=api_key,
            plan=plan,
            label=label,
            expires_at=expires_at,
            created_at=created_at,
        )

    def validate_api_key(self, api_key: str) -> SubscriptionRecord | None:
        if not api_key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM verified_payments WHERE api_key = ?", (api_key.strip(),)
            ).fetchone()
        if row is None:
            return None
        rec = SubscriptionRecord(**{k: row[k] for k in SubscriptionRecord.model_fields})
        try:
            exp = datetime.fromisoformat(rec.expires_at)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp <= datetime.now(UTC):
                return None
        except ValueError:
            return None
        return rec

    def save_scan(self, report: dict[str, Any]) -> int:
        summary = report.get("summary") or {}
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO scan_history
                    (captured_at_utc, negrisk_alerts, monotonicity_alerts, cross_venue_alerts, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    str(report.get("captured_at_utc") or datetime.now(UTC).isoformat()),
                    int(summary.get("negrisk_passing_hurdle") or 0),
                    int(summary.get("monotonicity_violations") or 0),
                    int(summary.get("cross_venue_passing_hurdle") or 0),
                    json.dumps(report, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid or 0)

    def latest_scan(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM scan_history ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])

    def revenue_summary(self) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._connect() as conn:
            tot = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(amount_usdc), 0.0) AS usdc FROM verified_payments"
            ).fetchone()
            act = conn.execute(
                "SELECT COUNT(*) AS cnt FROM verified_payments WHERE expires_at > ?",
                (now_iso,),
            ).fetchone()
            scans = conn.execute("SELECT COUNT(*) AS cnt FROM scan_history").fetchone()
        return {
            "total_verified_payments": int(tot["cnt"]),
            "total_verified_usdc": round(float(tot["usdc"]), 4),
            "active_subscribers": int(act["cnt"]),
            "total_scans_recorded": int(scans["cnt"]),
        }
