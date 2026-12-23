"""Model-aware pricing lookup with internal live catalog cache and default fallback.

Lookup chain (runs strictly inside the MCP server with zero extra Agent tokens):
1. Optional live pricing catalog (LiteLLM public JSON) with in-memory + disk TTL cache.
2. Built-in model table (`MODEL_OUTPUT_COST_USD`) if live lookup fails/disabled/missing.
3. Built-in default tier fallback (`DEFAULT_FALLBACK_COST_USD`) for unknown models/tiers.

IMPORTANT:
- Prices below are ESTIMATES based on standard output-token rates
  and exclude input tokens (text/reference images) and applicable taxes.
- Actual billing is determined solely by Google AI Studio / Cloud invoices.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

logger = logging.getLogger("imagerelay")

DEFAULT_MODEL = "gemini-nano-banana-3"

ENV_PRICING_LIVE = "IMAGERELAY_PRICING_LIVE_LOOKUP"
ENV_PRICING_URL = "IMAGERELAY_PRICING_URL"
ENV_PRICING_TTL = "IMAGERELAY_PRICING_TTL_SECONDS"
ENV_PRICING_TIMEOUT = "IMAGERELAY_PRICING_TIMEOUT_SECONDS"
ENV_PRICING_CACHE = "IMAGERELAY_PRICING_CACHE"

DEFAULT_PRICING_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)
DEFAULT_PRICING_TTL_SECONDS = 86_400  # 24 hours
DEFAULT_PRICING_TIMEOUT_SECONDS = 5.0
DEFAULT_PRICING_CACHE_PATH = Path.home() / ".imagerelay" / "pricing_cache.json"

STANDARD_IMAGE_OUTPUT_TOKENS: dict[str, int] = {
    "1K": 1120,
    "2K": 1680,
    "4K": 3780,
}

# Standard tier pricing per image based on published output-token rates:
# gemini-nano-banana-3: $30.00 / 1M image output tokens
#   1K = 1,120 tokens -> $0.0336
#   2K = 1,680 tokens -> $0.0504
#   4K = 3,780 tokens -> $0.1130
MODEL_OUTPUT_COST_USD: dict[str, dict[str, float]] = {
    "gemini-nano-banana-3": {
        "1K": 0.0336,
        "2K": 0.0504,
        "4K": 0.1130,
    },
}

DEFAULT_FALLBACK_COST_USD: dict[str, float] = {
    "1K": 0.0336,
    "2K": 0.0504,
    "4K": 0.1130,
}

MODEL_PRICING_BASIS: dict[str, str] = {
    "gemini-nano-banana-3": (
        "Default built-in rate: standard image output tokens ($30/1M output tokens); "
        "excludes input text/image tokens and taxes."
    ),
}

_cache_lock = threading.Lock()
_mem_catalog: dict[str, Any] | None = None
_mem_catalog_fetched_at: float = 0.0
_mem_catalog_url: str = ""


@dataclass(frozen=True)
class CostEstimate:
    """Estimated cost result tied to a specific model, resolution, and lookup source."""

    model: str
    image_size: str
    estimated_usd: float | None
    pricing_basis: str
    source: str = "default_model"  # "live" | "cache" | "default_model" | "default_fallback"


def reset_pricing_cache() -> None:
    """Clear in-memory pricing catalog cache (primarily for tests)."""
    global _mem_catalog, _mem_catalog_fetched_at, _mem_catalog_url
    with _cache_lock:
        _mem_catalog = None
        _mem_catalog_fetched_at = 0.0
        _mem_catalog_url = ""


def _is_truthy(value: str | None, *, default: bool = True) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _canonical_model_id(model: str) -> str:
    """Strip optional 'models/' prefix for registry lookup."""
    cleaned = model.strip()
    if cleaned.startswith("models/"):
        cleaned = cleaned[len("models/") :]
    return cleaned


def _get_pricing_settings() -> tuple[bool, str, float, float, Path]:
    live_enabled = _is_truthy(os.getenv(ENV_PRICING_LIVE), default=True)
    url = os.getenv(ENV_PRICING_URL, "").strip() or DEFAULT_PRICING_URL
    try:
        ttl = float(os.getenv(ENV_PRICING_TTL, "").strip() or DEFAULT_PRICING_TTL_SECONDS)
        if ttl < 0:
            ttl = DEFAULT_PRICING_TTL_SECONDS
    except ValueError:
        ttl = DEFAULT_PRICING_TTL_SECONDS
    try:
        timeout = float(
            os.getenv(ENV_PRICING_TIMEOUT, "").strip() or DEFAULT_PRICING_TIMEOUT_SECONDS
        )
        if timeout <= 0:
            timeout = DEFAULT_PRICING_TIMEOUT_SECONDS
    except ValueError:
        timeout = DEFAULT_PRICING_TIMEOUT_SECONDS
    raw_cache = os.getenv(ENV_PRICING_CACHE, "").strip()
    cache_path = Path(raw_cache).expanduser() if raw_cache else DEFAULT_PRICING_CACHE_PATH
    return live_enabled, url, ttl, timeout, cache_path


def _filter_image_entries(raw_catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Keep only relevant image/gemini model entries so disk cache stays tiny."""
    filtered: dict[str, dict[str, Any]] = {}
    for key, val in raw_catalog.items():
        if not isinstance(val, dict):
            continue
        kl = key.lower()
        mode = str(val.get("mode", "")).lower()
        if mode == "image_generation" or "image" in kl or "banana" in kl:
            if kl.startswith("gemini") or "banana" in kl:
                filtered[key] = val
    return filtered


def _read_disk_cache(cache_path: Path, expected_url: str, ttl: float, now: float) -> dict[str, Any] | None:
    if ttl <= 0 or not cache_path.is_file():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("url") != expected_url:
        return None
    fetched_at = payload.get("fetched_at")
    models = payload.get("models")
    if not isinstance(fetched_at, (int, float)) or not isinstance(models, dict):
        return None
    if now - float(fetched_at) >= ttl:
        return None
    return models


def _write_disk_cache(cache_path: Path, url: str, fetched_at: float, models: dict[str, Any]) -> None:
    tmp_path: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(
            {"url": url, "fetched_at": fetched_at, "models": models},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=cache_path.parent,
            prefix=".pricing_",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, cache_path)
        tmp_path = None
    except OSError as exc:
        logger.warning("Failed to write pricing cache: %s", exc)
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _get_live_catalog(
    url: str, ttl: float, timeout: float, cache_path: Path
) -> tuple[dict[str, Any] | None, str]:
    """Return (catalog_dict, source) where source is 'cache', 'live', or 'none'."""
    global _mem_catalog, _mem_catalog_fetched_at, _mem_catalog_url
    now = time.time()

    with _cache_lock:
        if (
            _mem_catalog is not None
            and _mem_catalog_url == url
            and ttl > 0
            and (now - _mem_catalog_fetched_at) < ttl
        ):
            return _mem_catalog, "cache"

        disk_models = _read_disk_cache(cache_path, url, ttl, now)
        if disk_models is not None:
            _mem_catalog = disk_models
            _mem_catalog_fetched_at = now
            _mem_catalog_url = url
            return disk_models, "cache"

    # Network fetch outside the lock so concurrent reads don't stall on socket IO.
    try:
        resp = httpx2.get(
            url,
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "ImageRelay/0.2"},
        )
        resp.raise_for_status()
        raw_data = resp.json()
        if not isinstance(raw_data, dict):
            raise ValueError("Pricing catalog root JSON is not an object")
    except Exception as exc:
        logger.warning("Live pricing lookup failed (%s); falling back to defaults.", exc)
        return None, "none"

    filtered = _filter_image_entries(raw_data)
    fetched_at = time.time()
    with _cache_lock:
        _mem_catalog = filtered
        _mem_catalog_fetched_at = fetched_at
        _mem_catalog_url = url
    _write_disk_cache(cache_path, url, fetched_at, filtered)
    return filtered, "live"


def _positive_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def _compute_live_price(entry: dict[str, Any], tier: str) -> tuple[float | None, str | None]:
    """Extract estimated per-image USD price and basis from a catalog entry."""
    # Priority 1: Explicit tier-specific per-image rate (e.g. output_cost_per_image_2K).
    tier_key = f"output_cost_per_image_{tier}"
    tier_cost = _positive_float(entry.get(tier_key))
    if tier_cost is not None:
        return round(tier_cost, 4), f"Live catalog {tier_key}; excludes input tokens & taxes."

    # Priority 2: Image output token rate * standard tier token count.
    token_rate = _positive_float(entry.get("output_cost_per_image_token"))
    token_count = STANDARD_IMAGE_OUTPUT_TOKENS.get(tier)
    if token_rate is not None and token_count is not None:
        est = round(token_rate * token_count, 4)
        per_m = token_rate * 1_000_000
        return (
            est,
            f"Live catalog output_cost_per_image_token (${per_m:.2f}/1M * {token_count} tokens); "
            "excludes input tokens & taxes.",
        )

    # Priority 3: Base per-image output cost (used for default 1K tier).
    if tier == "1K":
        base_cost = _positive_float(entry.get("output_cost_per_image"))
        if base_cost is not None:
            return round(base_cost, 4), "Live catalog output_cost_per_image (1K); excludes input tokens & taxes."

    return None, None


def estimate_image_cost(model: str, image_size: str) -> CostEstimate:
    """Resolve estimated per-image cost via live catalog -> cache -> built-in default."""
    canonical = _canonical_model_id(model)
    tier = image_size.strip().upper()

    live_enabled, url, ttl, timeout, cache_path = _get_pricing_settings()
    if live_enabled:
        catalog, catalog_source = _get_live_catalog(url, ttl, timeout, cache_path)
        if catalog is not None:
            for candidate_key in (canonical, f"gemini/{canonical}"):
                entry = catalog.get(candidate_key)
                if isinstance(entry, dict):
                    est, basis = _compute_live_price(entry, tier)
                    if est is not None and basis is not None:
                        return CostEstimate(
                            model=canonical,
                            image_size=tier,
                            estimated_usd=est,
                            pricing_basis=basis,
                            source=catalog_source,
                        )

    # Step B: Built-in model-specific default table.
    model_table = MODEL_OUTPUT_COST_USD.get(canonical)
    if model_table is not None and tier in model_table:
        return CostEstimate(
            model=canonical,
            image_size=tier,
            estimated_usd=model_table[tier],
            pricing_basis=MODEL_PRICING_BASIS[canonical],
            source="default_model",
        )

    # Step C: Generic built-in default fallback for unknown models.
    fallback = DEFAULT_FALLBACK_COST_USD.get(tier)
    return CostEstimate(
        model=canonical,
        image_size=tier,
        estimated_usd=fallback,
        pricing_basis=(
            f"Default fallback estimate for unknown model '{canonical}' at tier '{tier}'; "
            "verify actual rates in Google AI Studio / Cloud Billing."
        ),
        source="default_fallback",
    )
