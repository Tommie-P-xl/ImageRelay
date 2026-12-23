"""Model-aware estimated pricing registry for ImageRelay.

IMPORTANT:
- Prices below are ESTIMATES based on published standard output-token rates
  and exclude input tokens (text/reference images) and applicable taxes.
- Never silently reuse a default model's price when the active model changes.
- Actual billing is determined solely by Google AI Studio / Cloud invoices.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_MODEL = "gemini-nano-banana-3"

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

MODEL_PRICING_BASIS: dict[str, str] = {
    "gemini-nano-banana-3": (
        "Standard image output tokens ($30/1M output tokens); "
        "excludes input text/image tokens and taxes."
    ),
}


@dataclass(frozen=True)
class CostEstimate:
    """Estimated cost result tied strictly to a specific model and resolution."""

    model: str
    image_size: str
    estimated_usd: float | None
    pricing_basis: str


def _canonical_model_id(model: str) -> str:
    """Strip optional 'models/' prefix for registry lookup."""
    cleaned = model.strip()
    if cleaned.startswith("models/"):
        cleaned = cleaned[len("models/") :]
    return cleaned


def estimate_image_cost(model: str, image_size: str) -> CostEstimate:
    """Return a model-aware cost estimate, or None for unknown models/tiers."""
    canonical = _canonical_model_id(model)
    tier = image_size.strip().upper()
    model_table = MODEL_OUTPUT_COST_USD.get(canonical)
    if model_table is None:
        return CostEstimate(
            model=canonical,
            image_size=tier,
            estimated_usd=None,
            pricing_basis=(
                f"Unknown pricing for model '{canonical}'. "
                "Verify rates in Google AI Studio / Cloud Billing."
            ),
        )
    price = model_table.get(tier)
    if price is None:
        return CostEstimate(
            model=canonical,
            image_size=tier,
            estimated_usd=None,
            pricing_basis=f"Unknown pricing for model '{canonical}' at tier '{tier}'.",
        )
    return CostEstimate(
        model=canonical,
        image_size=tier,
        estimated_usd=price,
        pricing_basis=MODEL_PRICING_BASIS[canonical],
    )
