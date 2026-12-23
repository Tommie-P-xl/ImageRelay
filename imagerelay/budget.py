"""Lightweight server-side budget and concurrency guardrails backed by SQLite.

IMPORTANT:
- Enforces local *estimated* budget limits (daily count, daily USD, per-request USD,
  max resolution, and concurrency) using Python stdlib sqlite3 + threading.
- This is NOT an absolute guarantee of Google Cloud / AI Studio billing caps.
  Always configure a Spend Cap in Google AI Studio for authoritative protection.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

RESOLUTION_RANK: dict[str, int] = {"1K": 1, "2K": 2, "4K": 3}

DEFAULT_MAX_RESOLUTION = "4K"
DEFAULT_MAX_COST_PER_REQUEST_USD = 0.25
DEFAULT_DAILY_MAX_IMAGES = 50
DEFAULT_DAILY_MAX_USD = 2.00
DEFAULT_MAX_CONCURRENT = 2
DEFAULT_BUDGET_DB = Path.home() / ".imagerelay" / "budget.sqlite3"


def _parse_float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ToolError(f"Invalid float for {name}: '{raw}'.") from exc
    if value < 0:
        raise ToolError(f"{name} must be >= 0 (0 disables limit).")
    return value


def _parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ToolError(f"Invalid integer for {name}: '{raw}'.") from exc
    if value < 0:
        raise ToolError(f"{name} must be >= 0 (0 disables limit).")
    return value


@dataclass(frozen=True)
class BudgetConfig:
    """Server-side budget constraints loaded from environment variables."""

    max_resolution: str = DEFAULT_MAX_RESOLUTION
    max_cost_per_request_usd: float = DEFAULT_MAX_COST_PER_REQUEST_USD
    daily_max_images: int = DEFAULT_DAILY_MAX_IMAGES
    daily_max_usd: float = DEFAULT_DAILY_MAX_USD
    max_concurrent: int = DEFAULT_MAX_CONCURRENT
    db_path: Path = DEFAULT_BUDGET_DB

    @classmethod
    def from_env(cls) -> BudgetConfig:
        max_res = (
            os.getenv("IMAGERELAY_MAX_RESOLUTION", DEFAULT_MAX_RESOLUTION)
            .strip()
            .upper()
        )
        if max_res not in RESOLUTION_RANK:
            raise ToolError(
                f"Invalid IMAGERELAY_MAX_RESOLUTION '{max_res}'. Allowed: 1K, 2K, 4K."
            )
        raw_db = os.getenv("IMAGERELAY_BUDGET_DB", "").strip()
        db_path = Path(raw_db).expanduser() if raw_db else DEFAULT_BUDGET_DB
        return cls(
            max_resolution=max_res,
            max_cost_per_request_usd=_parse_float_env(
                "IMAGERELAY_MAX_COST_PER_REQUEST_USD", DEFAULT_MAX_COST_PER_REQUEST_USD
            ),
            daily_max_images=_parse_int_env(
                "IMAGERELAY_DAILY_MAX_IMAGES", DEFAULT_DAILY_MAX_IMAGES
            ),
            daily_max_usd=_parse_float_env(
                "IMAGERELAY_DAILY_MAX_USD", DEFAULT_DAILY_MAX_USD
            ),
            max_concurrent=_parse_int_env(
                "IMAGERELAY_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT
            ),
            db_path=db_path,
        )


@dataclass(frozen=True)
class BudgetReservation:
    """Tracks a single in-flight API call reservation."""

    reservation_id: str
    utc_day: str
    estimated_usd: float
    db_path: Path
    uses_semaphore: bool


class BudgetGuard:
    """Atomic SQLite-backed daily budget & concurrency limiter."""

    def __init__(self, config: BudgetConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._semaphore = (
            threading.BoundedSemaphore(config.max_concurrent)
            if config.max_concurrent > 0
            else None
        )
        self._initialized_db: Path | None = None

    def _connect(self) -> sqlite3.Connection:
        self.config.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.config.db_path),
            timeout=10.0,
            isolation_level=None,  # Explicit BEGIN IMMEDIATE transactions.
        )
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usage_ledger (
                id TEXT PRIMARY KEY,
                utc_day TEXT NOT NULL,
                created_at TEXT NOT NULL,
                model TEXT NOT NULL,
                image_size TEXT NOT NULL,
                estimated_usd REAL NOT NULL,
                status TEXT NOT NULL
            )
            """
        )
        return conn

    def _today_utc(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def acquire(
        self,
        *,
        model: str,
        image_size: str,
        estimated_usd: float | None,
    ) -> BudgetReservation:
        """Enforce limits and atomically reserve budget before calling paid API."""
        tier = image_size.strip().upper()
        if RESOLUTION_RANK.get(tier, 99) > RESOLUTION_RANK[self.config.max_resolution]:
            raise ToolError(
                f"Requested resolution '{tier}' exceeds server limit "
                f"IMAGERELAY_MAX_RESOLUTION={self.config.max_resolution}."
            )

        # Conservative accounting when a custom model has unknown pricing.
        cost_for_ledger = estimated_usd if estimated_usd is not None else 0.0
        if (
            estimated_usd is not None
            and self.config.max_cost_per_request_usd > 0
            and estimated_usd > self.config.max_cost_per_request_usd + 1e-9
        ):
            raise ToolError(
                f"Estimated request cost (${estimated_usd:.4f}) exceeds server cap "
                f"IMAGERELAY_MAX_COST_PER_REQUEST_USD=${self.config.max_cost_per_request_usd:.2f}."
            )

        uses_sem = self._semaphore is not None
        if self._semaphore is not None and not self._semaphore.acquire(blocking=False):
            raise ToolError(
                f"Concurrency limit reached (IMAGERELAY_MAX_CONCURRENT={self.config.max_concurrent}). "
                "Wait for in-flight image generation to finish."
            )

        utc_day = self._today_utc()
        now_iso = datetime.now(timezone.utc).isoformat()
        reservation_id = uuid.uuid4().hex

        try:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        """
                        SELECT COUNT(*), COALESCE(SUM(estimated_usd), 0.0)
                        FROM usage_ledger
                        WHERE utc_day = ?
                          AND status IN ('reserved', 'committed', 'uncertain')
                        """,
                        (utc_day,),
                    ).fetchone()
                    used_count = int(row[0]) if row else 0
                    used_usd = float(row[1]) if row else 0.0

                    if (
                        self.config.daily_max_images > 0
                        and used_count + 1 > self.config.daily_max_images
                    ):
                        conn.execute("ROLLBACK")
                        raise ToolError(
                            f"Daily image limit reached ({used_count}/{self.config.daily_max_images} UTC). "
                            "Adjust IMAGERELAY_DAILY_MAX_IMAGES to raise the local limit."
                        )

                    if (
                        self.config.daily_max_usd > 0
                        and used_usd + cost_for_ledger > self.config.daily_max_usd + 1e-9
                    ):
                        conn.execute("ROLLBACK")
                        raise ToolError(
                            f"Daily estimated spend limit reached "
                            f"(${used_usd:.4f} + ${cost_for_ledger:.4f} > ${self.config.daily_max_usd:.2f} UTC). "
                            "Adjust IMAGERELAY_DAILY_MAX_USD to raise the local limit."
                        )

                    conn.execute(
                        """
                        INSERT INTO usage_ledger
                            (id, utc_day, created_at, model, image_size, estimated_usd, status)
                        VALUES (?, ?, ?, ?, ?, ?, 'reserved')
                        """,
                        (reservation_id, utc_day, now_iso, model, tier, cost_for_ledger),
                    )
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                finally:
                    conn.close()
        except Exception:
            if self._semaphore is not None:
                self._semaphore.release()
            raise

        return BudgetReservation(
            reservation_id=reservation_id,
            utc_day=utc_day,
            estimated_usd=cost_for_ledger,
            db_path=self.config.db_path,
            uses_semaphore=uses_sem,
        )

    def _finalize(self, reservation: BudgetReservation, status: str) -> None:
        try:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute(
                        "UPDATE usage_ledger SET status = ? WHERE id = ?",
                        (status, reservation.reservation_id),
                    )
                finally:
                    conn.close()
        finally:
            if reservation.uses_semaphore and self._semaphore is not None:
                self._semaphore.release()

    def commit(self, reservation: BudgetReservation) -> None:
        """Mark a reservation as completed (remains counted in daily totals)."""
        self._finalize(reservation, "committed")

    def release(self, reservation: BudgetReservation) -> None:
        """Release a reservation for definitive pre-billing / 4xx failures."""
        self._finalize(reservation, "released")

    def mark_uncertain(self, reservation: BudgetReservation) -> None:
        """Keep a reservation counted when timeout/network/5xx billing status is uncertain."""
        self._finalize(reservation, "uncertain")

    def daily_usage(self, utc_day: str | None = None) -> tuple[int, float]:
        """Return (counted_images, estimated_usd) for the given UTC day."""
        day = utc_day or self._today_utc()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT COUNT(*), COALESCE(SUM(estimated_usd), 0.0)
                    FROM usage_ledger
                    WHERE utc_day = ?
                      AND status IN ('reserved', 'committed', 'uncertain')
                    """,
                    (day,),
                ).fetchone()
                return (int(row[0]), float(row[1])) if row else (0, 0.0)
            finally:
                conn.close()
