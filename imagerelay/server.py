"""ImageRelay MCP Server — token-efficient image generation bridge for AI agents.

Compatible with any standard MCP client (Codex, Claude Code, Claude Desktop, Cursor,
Antigravity, Windsurf, Cline, and generic stdio / Streamable HTTP harnesses).

Uses ``mcp`` v2 SDK where ``FastMCP`` was renamed to ``MCPServer``.
All logs are routed strictly to ``stderr`` so ``stdio`` JSON-RPC stays clean.
"""

from __future__ import annotations

import argparse
import atexit
import base64
import hmac
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import anyio
import httpx2
import uvicorn
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from mcp.server.mcpserver import MCPServer as FastMCP
from mcp.server.mcpserver.exceptions import ToolError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .budget import BudgetConfig, BudgetGuard
from .pricing import DEFAULT_MODEL, estimate_image_cost
from .security import (
    DEFAULT_MAX_REF_IMAGES,
    DEFAULT_MAX_REF_IMAGE_MB,
    DEFAULT_MAX_REF_TOTAL_MB,
    atomic_write_bytes,
    extension_matches_mime,
    is_loopback_host,
    load_reference_images,
    parse_allowed_dirs,
    redact_secrets,
    sniff_image_mime,
    validate_output_path,
)

# Route all logs strictly to stderr so stdout remains pure JSON-RPC in stdio mode.
logger = logging.getLogger("imagerelay")
if not logger.handlers:
    _stderr_handler = logging.StreamHandler(sys.stderr)
    _stderr_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logger.addHandler(_stderr_handler)
logger.setLevel(logging.INFO)
logger.propagate = False

# Load optional .env adjacent to repository root without overriding client env vars.
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
if _ENV_FILE.is_file():
    load_dotenv(dotenv_path=_ENV_FILE, override=False)

ENV_API_KEY = "GEMINI_API_KEY"
ENV_MODEL = "GEMINI_IMAGE_MODEL"
ENV_TIMEOUT = "GEMINI_IMAGE_TIMEOUT_SECONDS"
ENV_ALLOWED_DIRS = "IMAGERELAY_ALLOWED_DIRS"
ENV_ALLOW_OVERWRITE = "IMAGERELAY_ALLOW_OVERWRITE"
ENV_MAX_REF_IMAGES = "IMAGERELAY_MAX_REF_IMAGES"
ENV_MAX_REF_IMAGE_MB = "IMAGERELAY_MAX_REF_IMAGE_MB"
ENV_MAX_REF_TOTAL_MB = "IMAGERELAY_MAX_REF_TOTAL_MB"
ENV_VERBOSE_RESPONSE = "IMAGERELAY_VERBOSE_RESPONSE"
ENV_STATS_LOG = "IMAGERELAY_STATS_LOG"
ENV_HTTP_TOKEN = "IMAGERELAY_HTTP_TOKEN"

DEFAULT_TIMEOUT_SECONDS = 180
PLACEHOLDER_API_KEY = "YOUR_GEMINI_API_KEY"

SUPPORTED_ASPECT_RATIOS: tuple[str, ...] = (
    "1:1",
    "16:9",
    "9:16",
    "4:3",
    "3:4",
    "3:2",
    "2:3",
)
SUPPORTED_IMAGE_SIZES: tuple[str, ...] = ("1K", "2K", "4K")

SAFETY_FINISH_REASONS: frozenset[str] = frozenset(
    {
        "SAFETY",
        "IMAGE_SAFETY",
        "PROHIBITED_CONTENT",
        "IMAGE_PROHIBITED_CONTENT",
        "RECITATION",
        "IMAGE_RECITATION",
        "BLOCKLIST",
        "SPII",
    }
)

# Concise English instructions (~90-105 tokens; empirically leaner than Chinese
# on both o200k_base and cl100k_base) without repeating tool schema details.
SERVER_INSTRUCTIONS = (
    "ImageRelay generates/edits images via paid API and saves them to disk. "
    "Rules: (1) Prefer built-in image tools unless the user explicitly asks for ImageRelay or Gemini API. "
    "(2) If falling back from unavailable built-in tools, state estimated cost "
    "(1K ~$0.034, 2K ~$0.050, 4K ~$0.113) and obtain user approval first. "
    "(3) Explicit requests run directly within server budget limits. "
    "(4) Default to 1K; refine prompts concisely without unnecessary expansion."
)

mcp = FastMCP(
    name="ImageRelay",
    instructions=SERVER_INSTRUCTIONS,
    log_level="WARNING",
)

# Thread-safe reusable GenAI client cache & cleanup hook.
_client_lock = threading.Lock()
_cached_client: genai.Client | None = None
_cached_client_key: tuple[str, int] | None = None

# Thread-safe budget guard cache keyed by BudgetConfig.
_budget_lock = threading.Lock()
_cached_budget_guard: BudgetGuard | None = None
_cached_budget_config: BudgetConfig | None = None


def _is_truthy(value: str | None) -> bool:
    return bool(value and value.strip().lower() in ("1", "true", "yes", "on"))


def _get_api_key() -> str:
    api_key = os.getenv(ENV_API_KEY, "").strip()
    if not api_key or api_key == PLACEHOLDER_API_KEY:
        raise ToolError(
            f"Missing or placeholder {ENV_API_KEY}. Set a valid Gemini API key in env or .env."
        )
    return api_key


def _get_model_name() -> str:
    return os.getenv(ENV_MODEL, "").strip() or DEFAULT_MODEL


def _get_timeout_seconds() -> int:
    raw = os.getenv(ENV_TIMEOUT, "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ToolError(f"{ENV_TIMEOUT} must be a positive integer.") from exc
    if value <= 0:
        raise ToolError(f"{ENV_TIMEOUT} must be > 0.")
    return value


def _get_float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ToolError(f"{name} must be a positive number.") from exc
    if value <= 0:
        raise ToolError(f"{name} must be > 0.")
    return value


def _get_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ToolError(f"{name} must be a positive integer.") from exc
    if value <= 0:
        raise ToolError(f"{name} must be > 0.")
    return value


def _normalize_aspect_ratio(aspect_ratio: str) -> str:
    normalized = aspect_ratio.strip()
    if normalized not in SUPPORTED_ASPECT_RATIOS:
        raise ToolError(
            f"Unsupported aspect_ratio '{aspect_ratio}'. Allowed: {', '.join(SUPPORTED_ASPECT_RATIOS)}."
        )
    return normalized


def _normalize_image_size(image_size: str) -> str:
    normalized = image_size.strip().upper()
    if normalized not in SUPPORTED_IMAGE_SIZES:
        raise ToolError(
            f"Unsupported image_size '{image_size}'. Allowed: {', '.join(SUPPORTED_IMAGE_SIZES)}."
        )
    return normalized


def _get_budget_guard() -> BudgetGuard:
    """Return a cached BudgetGuard matching current env config."""
    global _cached_budget_guard, _cached_budget_config
    cfg = BudgetConfig.from_env()
    with _budget_lock:
        if _cached_budget_guard is None or _cached_budget_config != cfg:
            _cached_budget_guard = BudgetGuard(cfg)
            _cached_budget_config = cfg
        return _cached_budget_guard


def _create_genai_client(api_key: str, timeout_seconds: int) -> genai.Client:
    """Instantiate a google-genai client targeting v1beta with retries disabled."""
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            api_version="v1beta",
            timeout=timeout_seconds * 1000,  # HttpOptions.timeout is in milliseconds.
            retry_options=types.HttpRetryOptions(attempts=1),  # Prevent silent duplicate paid calls.
        ),
    )


def _get_genai_client(api_key: str, timeout_seconds: int) -> genai.Client:
    """Return a reusable thread-safe google-genai Client, recreating if config changes."""
    global _cached_client, _cached_client_key
    key = (api_key, timeout_seconds)
    with _client_lock:
        if _cached_client is not None and _cached_client_key == key:
            return _cached_client
        old_client = _cached_client
        client = _create_genai_client(api_key, timeout_seconds)
        _cached_client = client
        _cached_client_key = key
    if old_client is not None:
        _safe_close_client(old_client)
    return client


def _safe_close_client(client: Any) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def close_genai_client() -> None:
    """Close and reset the cached GenAI client."""
    global _cached_client, _cached_client_key
    with _client_lock:
        client = _cached_client
        _cached_client = None
        _cached_client_key = None
    if client is not None:
        _safe_close_client(client)


atexit.register(close_genai_client)


def _enum_name(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "name"):
        return str(value.name)
    return str(value)


def _serialize_modality_details(details: Any) -> list[dict[str, Any]] | None:
    if not details:
        return None
    out: list[dict[str, Any]] = []
    for item in details:
        modality = _enum_name(getattr(item, "modality", None)) or None
        token_count = getattr(item, "token_count", None)
        out.append({"modality": modality, "token_count": token_count})
    return out


def _extract_usage_metadata(response: Any) -> dict[str, Any]:
    """Extract reported Gemini usage_metadata without fabricating absent values."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return {
            "prompt_token_count": None,
            "candidates_token_count": None,
            "total_token_count": None,
            "thoughts_token_count": None,
            "cached_content_token_count": None,
            "prompt_tokens_details": None,
            "candidates_tokens_details": None,
            "service_tier": None,
            "traffic_type": None,
        }
    return {
        "prompt_token_count": getattr(meta, "prompt_token_count", None),
        "candidates_token_count": getattr(meta, "candidates_token_count", None),
        "total_token_count": getattr(meta, "total_token_count", None),
        "thoughts_token_count": getattr(meta, "thoughts_token_count", None),
        "cached_content_token_count": getattr(meta, "cached_content_token_count", None),
        "prompt_tokens_details": _serialize_modality_details(
            getattr(meta, "prompt_tokens_details", None)
        ),
        "candidates_tokens_details": _serialize_modality_details(
            getattr(meta, "candidates_tokens_details", None)
        ),
        "service_tier": _enum_name(getattr(meta, "service_tier", None)) or None,
        "traffic_type": _enum_name(getattr(meta, "traffic_type", None)) or None,
    }


def _extract_image_from_response(response: Any) -> tuple[bytes, str]:
    """Extract raw image bytes and reported MIME type from GenerateContentResponse."""
    prompt_feedback = getattr(response, "prompt_feedback", None)
    if prompt_feedback is not None:
        block_reason = _enum_name(getattr(prompt_feedback, "block_reason", None))
        if block_reason and block_reason.upper() != "BLOCK_REASON_UNSPECIFIED":
            raise ToolError(
                f"Blocked by safety policy ({block_reason}). Adjust prompt and retry."
            )

    candidates = getattr(response, "candidates", None) or []
    finish_reasons: list[str] = []

    for candidate in candidates:
        reason = _enum_name(getattr(candidate, "finish_reason", None))
        if reason:
            finish_reasons.append(reason)
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            inline_data = getattr(part, "inline_data", None)
            if inline_data is not None:
                raw_data = getattr(inline_data, "data", None)
                if raw_data:
                    if isinstance(raw_data, bytes):
                        image_bytes = raw_data
                    elif isinstance(raw_data, str):
                        try:
                            image_bytes = base64.b64decode(raw_data)
                        except ValueError as exc:
                            raise ToolError(
                                "Failed to decode base64 image payload from API."
                            ) from exc
                    else:
                        image_bytes = bytes(raw_data)
                    mime_type = (
                        getattr(inline_data, "mime_type", None) or "image/png"
                    ).strip()
                    return image_bytes, mime_type

    upper_reasons = {r.upper() for r in finish_reasons}
    if upper_reasons & SAFETY_FINISH_REASONS or any(
        "SAFETY" in r or "PROHIBITED" in r for r in upper_reasons
    ):
        raise ToolError(
            f"Blocked by safety filter ({', '.join(finish_reasons)}). Adjust prompt/references."
        )

    suffix = f" ({', '.join(finish_reasons)})" if finish_reasons else ""
    raise ToolError(f"Model returned no image data{suffix}. Refine prompt and retry.")


def _classify_api_error(exc: Exception) -> str:
    """Return 'release' for definitive non-billed 4xx errors, else 'uncertain'."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in (400, 401, 403, 404, 429):
            return "release"
        return "uncertain"
    return "uncertain"


def _format_api_error(
    exc: Exception, model: str, timeout_seconds: int, api_key: str
) -> str:
    """Convert exceptions to concise, actionable, secret-redacted messages."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        raw_msg = redact_secrets(str(getattr(exc, "message", None) or exc), (api_key,))
        lower_msg = raw_msg.lower()
        if (
            code in (401, 403)
            or "api_key_invalid" in lower_msg
            or "api key not valid" in lower_msg
            or "permission_denied" in lower_msg
        ):
            return f"Auth failed (HTTP {code}): check {ENV_API_KEY} and permissions for '{model}'."
        if code == 429 or any(
            kw in lower_msg
            for kw in ("resource_exhausted", "quota", "spend cap", "billing", "rate limit")
        ):
            return f"Quota/rate limit or Spend Cap hit (HTTP {code}). Check Google AI Studio billing and limits."
        if code == 404:
            return f"Model '{model}' not found (HTTP 404). Check {ENV_MODEL}."
        if code == 400 and any(
            kw in lower_msg for kw in ("safety", "prohibited", "blocked", "policy")
        ):
            return "Request blocked by safety policy (HTTP 400). Adjust prompt/references."
        if code == 400:
            return f"Invalid API request (HTTP 400): {raw_msg[:180]}"
        if code is not None and 500 <= int(code) < 600:
            return f"Gemini service unavailable (HTTP {code}). Retry later."
        return f"Gemini API error (HTTP {code}): {raw_msg[:180]}"

    if isinstance(exc, (TimeoutError, httpx2.TimeoutException)):
        return f"Request timed out after {timeout_seconds}s. Billing status may be uncertain; avoid blind retries."
    if isinstance(exc, httpx2.HTTPError):
        return f"Network error calling Gemini API: {redact_secrets(str(exc), (api_key,))[:160]}"
    if isinstance(exc, OSError):
        return f"IO error: {redact_secrets(str(exc), (api_key,))[:160]}"
    return f"Unexpected error ({type(exc).__name__}). Check server stderr logs."


def _append_stats_log(record: dict[str, Any]) -> None:
    stats_path = os.getenv(ENV_STATS_LOG, "").strip()
    if not stats_path:
        return
    try:
        p = Path(stats_path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("Failed to write stats log: %s", exc)


def _generate_image_sync(
    *,
    api_key: str,
    model: str,
    timeout_seconds: int,
    prompt: str,
    aspect_ratio: str,
    image_size: str,
    reference_images: list[tuple[bytes, str]],
) -> tuple[bytes, str, dict[str, Any]]:
    """Run a single non-retrying google-genai generate_content request."""
    client = _get_genai_client(api_key, timeout_seconds)
    if reference_images:
        parts = [
            types.Part.from_bytes(data=data, mime_type=mime)
            for data, mime in reference_images
        ]
        contents: Any = [*parts, prompt]
    else:
        contents = prompt

    config = types.GenerateContentConfig(
        response_modalities=["IMAGE"],
        image_config=types.ImageConfig(
            aspect_ratio=aspect_ratio,
            image_size=image_size,
        ),
    )
    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=config,
    )
    usage = _extract_usage_metadata(response)
    image_bytes, mime_type = _extract_image_from_response(response)
    return image_bytes, mime_type, usage


@mcp.tool(structured_output=False)
async def generate_image(
    prompt: str,
    output_path: str,
    aspect_ratio: str = "16:9",
    image_size: str = "1K",
    reference_image_paths: list[str] | None = None,
    overwrite: bool = False,
) -> str:
    """Generate or edit an image via Gemini API and save it directly to disk.

    Args:
        prompt: Concise visual description (English recommended).
        output_path: Destination file path (parent directories created automatically).
        aspect_ratio: 1:1, 16:9, 9:16, 4:3, 3:4, 3:2, or 2:3.
        image_size: 1K, 2K, or 4K.
        reference_image_paths: Optional local image paths for editing or style reference.
        overwrite: Allow replacing an existing file at output_path.

    Returns:
        Compact JSON summary (path, size, estimated_usd). No Base64 image data is returned.
    """
    cleaned_prompt = prompt.strip()
    if not cleaned_prompt:
        raise ToolError("prompt must not be empty.")

    normalized_ratio = _normalize_aspect_ratio(aspect_ratio)
    normalized_size = _normalize_image_size(image_size)

    allowed_dirs = parse_allowed_dirs(os.getenv(ENV_ALLOWED_DIRS))
    allow_overwrite_env = _is_truthy(os.getenv(ENV_ALLOW_OVERWRITE))
    resolved_output = validate_output_path(
        output_path,
        overwrite=overwrite,
        allow_overwrite_env=allow_overwrite_env,
        allowed_dirs=allowed_dirs,
    )

    max_ref_count = _get_int_env(ENV_MAX_REF_IMAGES, DEFAULT_MAX_REF_IMAGES)
    max_ref_bytes = int(_get_float_env(ENV_MAX_REF_IMAGE_MB, DEFAULT_MAX_REF_IMAGE_MB) * 1024 * 1024)
    max_ref_total = int(_get_float_env(ENV_MAX_REF_TOTAL_MB, DEFAULT_MAX_REF_TOTAL_MB) * 1024 * 1024)
    reference_images = load_reference_images(
        reference_image_paths,
        allowed_dirs=allowed_dirs,
        max_count=max_ref_count,
        max_file_bytes=max_ref_bytes,
        max_total_bytes=max_ref_total,
    )

    api_key = _get_api_key()
    model = _get_model_name()
    timeout_seconds = _get_timeout_seconds()
    cost = await anyio.to_thread.run_sync(estimate_image_cost, model, normalized_size)

    guard = _get_budget_guard()
    reservation = guard.acquire(
        model=model,
        image_size=normalized_size,
        estimated_usd=cost.estimated_usd,
    )

    started = time.perf_counter()
    try:
        image_bytes, api_mime, usage = await anyio.to_thread.run_sync(
            lambda: _generate_image_sync(
                api_key=api_key,
                model=model,
                timeout_seconds=timeout_seconds,
                prompt=cleaned_prompt,
                aspect_ratio=normalized_ratio,
                image_size=normalized_size,
                reference_images=reference_images,
            )
        )
    except ToolError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        guard.mark_uncertain(reservation)
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "status": "error",
            "model": model,
            "image_size": normalized_size,
            "aspect_ratio": normalized_ratio,
            "latency_ms": latency_ms,
            "estimated_usd": cost.estimated_usd,
            "error": redact_secrets(str(exc), (api_key,)),
        }
        logger.warning("Image generation failed: %s", json.dumps(record, ensure_ascii=False))
        _append_stats_log(record)
        raise
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        action = _classify_api_error(exc)
        if action == "release":
            guard.release(reservation)
        else:
            guard.mark_uncertain(reservation)
        msg = _format_api_error(exc, model, timeout_seconds, api_key)
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "status": "error",
            "budget_action": action,
            "model": model,
            "image_size": normalized_size,
            "aspect_ratio": normalized_ratio,
            "latency_ms": latency_ms,
            "estimated_usd": cost.estimated_usd,
            "error": msg,
        }
        logger.error("Image generation error: %s", json.dumps(record, ensure_ascii=False))
        _append_stats_log(record)
        raise ToolError(msg) from exc

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    sniffed_mime = sniff_image_mime(image_bytes)
    effective_mime = sniffed_mime or api_mime

    if not extension_matches_mime(resolved_output, effective_mime):
        logger.warning(
            "Output extension '%s' does not match detected MIME '%s' for %s",
            resolved_output.suffix,
            effective_mime,
            resolved_output,
        )

    try:
        atomic_write_bytes(resolved_output, image_bytes)
    except OSError as exc:
        # Paid API succeeded; do NOT release reservation so budget stays honest.
        guard.commit(reservation)
        safe_err = redact_secrets(str(exc), (api_key,))
        logger.error("Atomic write failed for %s: %s", resolved_output, safe_err)
        raise ToolError(
            f"Image generated (billed) but failed to save to '{resolved_output}': {safe_err}"
        ) from exc

    guard.commit(reservation)

    telemetry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "status": "ok",
        "model": model,
        "image_size": normalized_size,
        "aspect_ratio": normalized_ratio,
        "mime_type": effective_mime,
        "bytes": len(image_bytes),
        "ref_count": len(reference_images),
        "latency_ms": latency_ms,
        "estimated_usd": cost.estimated_usd,
        "pricing_source": cost.source,
        "pricing_basis": cost.pricing_basis,
        "usage": usage,
        "output_path": str(resolved_output),
    }
    logger.info("Image generated: %s", json.dumps(telemetry, ensure_ascii=False))
    _append_stats_log(telemetry)

    payload: dict[str, Any] = {
        "path": str(resolved_output),
        "size": normalized_size,
        "estimated_usd": cost.estimated_usd,
    }
    if _is_truthy(os.getenv(ENV_VERBOSE_RESPONSE)):
        payload.update(
            {
                "model": model,
                "aspect_ratio": normalized_ratio,
                "mime_type": effective_mime,
                "bytes": len(image_bytes),
                "latency_ms": latency_ms,
                "usage": usage,
                "pricing_source": cost.source,
                "pricing_basis": cost.pricing_basis,
            }
        )
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class BearerAuthMiddleware:
    """Minimal ASGI middleware enforcing Bearer token authentication on HTTP routes."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            provided = headers.get(b"authorization", b"")
            if not hmac.compare_digest(provided, self._expected):
                response = JSONResponse(
                    {"error": "Unauthorized: valid Bearer token required."},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _validate_http_security(
    host: str,
    auth_token: str | None,
    allow_unauthenticated_remote: bool,
) -> None:
    """Enforce safe defaults for non-loopback Streamable HTTP deployments."""
    if is_loopback_host(host):
        return
    if not parse_allowed_dirs(os.getenv(ENV_ALLOWED_DIRS)):
        raise SystemExit(
            f"Refusing to bind non-loopback host '{host}' without {ENV_ALLOWED_DIRS} set. "
            "Configure allowed root directories to prevent arbitrary filesystem access."
        )
    if not auth_token and not allow_unauthenticated_remote:
        raise SystemExit(
            f"Refusing to bind non-loopback host '{host}' without authentication. "
            f"Set {ENV_HTTP_TOKEN} / --auth-token (or pass --allow-unauthenticated-remote explicitly)."
        )
    if not auth_token and allow_unauthenticated_remote:
        logger.warning(
            "Running unauthenticated Streamable HTTP on non-loopback host '%s'.", host
        )


def _build_http_app(
    *,
    host: str,
    path: str,
    auth_token: str | None,
) -> ASGIApp:
    app: ASGIApp = mcp.streamable_http_app(streamable_http_path=path, host=host)
    if auth_token:
        app = BearerAuthMiddleware(app, auth_token)
    return app


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="imagerelay",
        description="ImageRelay — lightweight, token-efficient MCP server for AI image generation.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http mode (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Bind port for streamable-http mode (default: 8765).",
    )
    parser.add_argument(
        "--path",
        default="/mcp",
        help="Endpoint path for streamable-http mode (default: /mcp).",
    )
    parser.add_argument(
        "--auth-token",
        default=None,
        help=f"Bearer token for streamable-http mode (falls back to {ENV_HTTP_TOKEN}).",
    )
    parser.add_argument(
        "--allow-unauthenticated-remote",
        action="store_true",
        help="Explicitly allow non-loopback HTTP binding without a Bearer token (unsafe).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """Primary CLI entry point (`imagerelay`)."""
    args = _parse_args(argv)
    if args.transport == "streamable-http":
        auth_token = (args.auth_token or os.getenv(ENV_HTTP_TOKEN, "")).strip() or None
        _validate_http_security(
            args.host,
            auth_token,
            args.allow_unauthenticated_remote,
        )
        app = _build_http_app(host=args.host, path=args.path, auth_token=auth_token)
        logger.info(
            "Starting ImageRelay over streamable-http at http://%s:%d%s (auth=%s)",
            args.host,
            args.port,
            args.path,
            "enabled" if auth_token else "none",
        )
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    else:
        mcp.run(transport="stdio")


def main_legacy(argv: list[str] | None = None) -> None:
    """Deprecated compatibility CLI alias (`gemini-image-mcp`)."""
    logger.warning(
        "CLI 'gemini-image-mcp' is deprecated and will be removed in a future release. "
        "Please migrate to 'imagerelay'."
    )
    main(argv)


if __name__ == "__main__":
    main()
