"""Universal, production-grade MCP Server for Gemini Nano Banana 3 image generation.

Compatible with any standard MCP client (Antigravity, Claude Code, Claude Desktop,
Cursor, Windsurf, Cline, and generic stdio / Streamable HTTP harnesses).

Uses ``mcp`` v2 SDK where ``FastMCP`` was renamed to ``MCPServer``.
All logs are routed strictly to ``stderr`` to keep ``stdio`` transport clean.
"""

from __future__ import annotations

import argparse
import base64
import logging
import mimetypes
import os
import sys
from pathlib import Path
from typing import Any

import anyio
import httpx2
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from mcp.server.mcpserver import MCPServer as FastMCP
from mcp.server.mcpserver.exceptions import ToolError

# Ensure logging goes strictly to stderr so stdout stays pure JSON-RPC in stdio mode.
logger = logging.getLogger("gemini_image_mcp")
if not logger.handlers:
    _stderr_handler = logging.StreamHandler(sys.stderr)
    _stderr_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logger.addHandler(_stderr_handler)
logger.setLevel(logging.INFO)
logger.propagate = False

# Load optional .env adjacent to this script without overriding client-provided env vars.
_ENV_FILE = Path(__file__).resolve().parent / ".env"
if _ENV_FILE.is_file():
    load_dotenv(dotenv_path=_ENV_FILE, override=False)

DEFAULT_MODEL = "gemini-nano-banana-3"
ENV_API_KEY = "GEMINI_API_KEY"
ENV_MODEL = "GEMINI_IMAGE_MODEL"
ENV_TIMEOUT = "GEMINI_IMAGE_TIMEOUT_SECONDS"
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
ESTIMATED_COST_USD: dict[str, float] = {
    "1K": 0.034,
    "2K": 0.050,
    "4K": 0.113,
}

IMAGE_EXTENSION_MIME_MAP: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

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

SERVER_INSTRUCTIONS = """
你是已接入 `gemini-image-mcp`（默认模型：Google Nano Banana 3 / `gemini-nano-banana-3`）的 Agent。
调用本服务生图前，必须严格遵守以下三条路由与费用控制策略：

1. 策略 A（内置额度耗尽兜底——必须先询问并提醒扣费）：
   - 如果当前 Agent 环境自带生图工具，且用户未明确指定使用本 MCP，请优先尝试内置生图工具。
   - 当内置生图额度用完、限流或不可用，但当前任务仍需要配图时，严禁静默调用本工具。
   - 必须主动向用户发起确认请求，明确询问：“内置生图额度已用尽，是否改用 `gemini-image-mcp`（Nano Banana 3）继续生图？”，
     并明确提醒本次调用将扣除用户的 Gemini API 付费/赠金额度及对应分辨率的预估费用：
     `1K` 约 $0.034/张，`2K` 约 $0.050/张，`4K` 约 $0.113/张。
   - 只有在用户明确同意后，才可调用 `generate_image`。

2. 策略 B（用户显式指定——直接执行）：
   - 当用户明确指定使用本 MCP（`gemini-image-mcp`）、Gemini API 或 Nano Banana 3 生图时，
     无需重复确认，直接调用 `generate_image` 生成。

3. 策略 C（默认省费与出图质量）：
   - 除非用户明确要求高清（如 `2K` 或 `4K`），否则默认使用 `image_size="1K"` 以节省 API 额度。
   - 调用前请自动将用户的中文或简短需求润色为细节丰富、构图清晰的高质量英文 `prompt`。
""".strip()

mcp = FastMCP(
    name="gemini-image-mcp",
    instructions=SERVER_INSTRUCTIONS,
    log_level="WARNING",
)


def _get_api_key() -> str:
    """Read and validate GEMINI_API_KEY from environment variables."""
    api_key = os.getenv(ENV_API_KEY, "").strip()
    if not api_key or api_key == PLACEHOLDER_API_KEY:
        raise ToolError(
            f"未配置有效的 `{ENV_API_KEY}` 环境变量。"
            f"请在 MCP 客户端配置或项目 `.env` 文件中填入真实的 Gemini API Key"
            f"（勿使用占位符 `{PLACEHOLDER_API_KEY}`）。"
        )
    return api_key


def _get_model_name() -> str:
    """Return the active Gemini image model name (env override supported)."""
    model = os.getenv(ENV_MODEL, "").strip()
    return model if model else DEFAULT_MODEL


def _get_timeout_seconds() -> int:
    """Read and validate the API request timeout in seconds."""
    raw = os.getenv(ENV_TIMEOUT, "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ToolError(
            f"环境变量 `{ENV_TIMEOUT}` 必须是正整数（秒），当前值为 `{raw}`。"
        ) from exc
    if value <= 0:
        raise ToolError(
            f"环境变量 `{ENV_TIMEOUT}` 必须大于 0 秒，当前值为 `{value}`。"
        )
    return value


def _normalize_aspect_ratio(aspect_ratio: str) -> str:
    """Normalize and validate requested aspect ratio."""
    normalized = aspect_ratio.strip()
    if normalized not in SUPPORTED_ASPECT_RATIOS:
        allowed = ", ".join(SUPPORTED_ASPECT_RATIOS)
        raise ToolError(
            f"不支持的画幅比例 `{aspect_ratio}`。允许的值为：{allowed}。"
        )
    return normalized


def _normalize_image_size(image_size: str) -> str:
    """Normalize resolution tier to uppercase and validate it."""
    normalized = image_size.strip().upper()
    if normalized not in SUPPORTED_IMAGE_SIZES:
        allowed = ", ".join(SUPPORTED_IMAGE_SIZES)
        raise ToolError(
            f"不支持的分辨率档位 `{image_size}`。仅允许：{allowed}（默认推荐 `1K`）。"
        )
    return normalized


def _detect_image_mime_type(path: Path) -> str:
    """Detect image MIME type from file extension with Windows-safe fallback."""
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSION_MIME_MAP:
        return IMAGE_EXTENSION_MIME_MAP[suffix]
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed and guessed.startswith("image/"):
        return guessed
    supported = ", ".join(sorted(IMAGE_EXTENSION_MIME_MAP.keys()))
    raise ToolError(
        f"参考文件 `{path}` 不是受支持的图片格式（后缀 `{suffix or '无'}`）。"
        f"支持格式：{supported}。"
    )


def _load_reference_images(paths: list[str] | None) -> list[types.Part]:
    """Validate and load local reference images into multimodal SDK Part objects."""
    if not paths:
        return []
    parts: list[types.Part] = []
    for raw_path in paths:
        cleaned = raw_path.strip()
        if not cleaned:
            raise ToolError("`reference_image_paths` 中存在空路径，请检查参数。")
        img_path = Path(cleaned).expanduser()
        if not img_path.exists():
            raise ToolError(f"参考图文件不存在：`{img_path}`。")
        if not img_path.is_file():
            raise ToolError(f"参考图路径不是有效文件：`{img_path}`。")
        mime_type = _detect_image_mime_type(img_path)
        try:
            data = img_path.read_bytes()
        except OSError as exc:
            raise ToolError(f"读取参考图 `{img_path}` 失败：{exc}") from exc
        if not data:
            raise ToolError(f"参考图文件为空：`{img_path}`。")
        parts.append(types.Part.from_bytes(data=data, mime_type=mime_type))
    return parts


def _create_genai_client(api_key: str, timeout_seconds: int) -> genai.Client:
    """Instantiate a google-genai client targeting v1beta with explicit timeout."""
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            api_version="v1beta",
            timeout=timeout_seconds * 1000,  # HttpOptions.timeout is in milliseconds.
        ),
    )


def _enum_name(value: Any) -> str:
    """Extract readable name from Enum or string values."""
    if value is None:
        return ""
    if hasattr(value, "name"):
        return str(value.name)
    return str(value)


def _extract_image_from_response(response: Any) -> tuple[bytes, str]:
    """Extract raw image bytes and MIME type from a GenerateContentResponse."""
    prompt_feedback = getattr(response, "prompt_feedback", None)
    if prompt_feedback is not None:
        block_reason = _enum_name(getattr(prompt_feedback, "block_reason", None))
        if block_reason and block_reason.upper() != "BLOCK_REASON_UNSPECIFIED":
            block_msg = getattr(prompt_feedback, "block_reason_message", None) or ""
            detail = f"（{block_msg}）" if block_msg else ""
            raise ToolError(
                f"生图请求被安全策略拦截（原因：{block_reason}）{detail}。"
                "请调整描述词后重试。"
            )

    candidates = getattr(response, "candidates", None) or []
    text_snippets: list[str] = []
    finish_reasons: list[str] = []
    finish_messages: list[str] = []

    for candidate in candidates:
        reason = _enum_name(getattr(candidate, "finish_reason", None))
        if reason:
            finish_reasons.append(reason)
        fmsg = getattr(candidate, "finish_message", None)
        if fmsg:
            finish_messages.append(str(fmsg))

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
                                f"解析模型返回的 Base64 图片数据失败：{exc}"
                            ) from exc
                    else:
                        image_bytes = bytes(raw_data)
                    mime_type = (
                        getattr(inline_data, "mime_type", None) or "image/png"
                    ).strip()
                    return image_bytes, mime_type
            text = getattr(part, "text", None)
            if text:
                text_snippets.append(str(text).strip())

    upper_reasons = {r.upper() for r in finish_reasons}
    if upper_reasons & SAFETY_FINISH_REASONS or any(
        "SAFETY" in r or "PROHIBITED" in r for r in upper_reasons
    ):
        reason_str = ", ".join(finish_reasons)
        msg_str = f"；说明：{' | '.join(finish_messages)}" if finish_messages else ""
        raise ToolError(
            f"生成结果被安全过滤拦截（finish_reason: {reason_str}{msg_str}）。"
            "请修改 prompt 或更换参考图后重试。"
        )

    extra_parts: list[str] = []
    if finish_reasons:
        extra_parts.append(f"finish_reason={', '.join(finish_reasons)}")
    if finish_messages:
        extra_parts.append(f"说明={' | '.join(finish_messages)}")
    if text_snippets:
        preview = " ".join(text_snippets)[:200]
        extra_parts.append(f"模型文本回复={preview}")
    extra = f"（{'；'.join(extra_parts)}）" if extra_parts else ""
    raise ToolError(
        f"模型未返回任何图片数据{extra}。请尝试优化英文 prompt 或稍后重试。"
    )


def _format_api_error(exc: Exception, model: str, timeout_seconds: int) -> str:
    """Convert SDK / network exceptions into actionable Chinese error messages."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        message = str(getattr(exc, "message", None) or exc)
        lower_msg = message.lower()

        if (
            code in (401, 403)
            or "api_key_invalid" in lower_msg
            or "api key not valid" in lower_msg
            or "permission_denied" in lower_msg
        ):
            return (
                f"Gemini API 鉴权失败（HTTP {code}）：API Key 无效、已过期或无权限访问模型 `{model}`。"
                f"请检查 `{ENV_API_KEY}` 配置。详情：{message}"
            )
        if code == 429 or any(
            kw in lower_msg
            for kw in (
                "resource_exhausted",
                "quota",
                "spend cap",
                "spending cap",
                "billing",
                "rate limit",
            )
        ):
            return (
                f"Gemini API 额度不足、触发限流或触及消费上限（Spend Cap）（HTTP {code}）。"
                f"请前往 Google AI Studio 检查配额、账单状态及 Spend Cap 设置。详情：{message}"
            )
        if code == 404:
            return (
                f"找不到指定的生图模型 `{model}`（HTTP 404）。"
                f"请检查环境变量 `{ENV_MODEL}` 是否正确或当前 Key 是否有权访问该模型。详情：{message}"
            )
        if code == 400 and any(
            kw in lower_msg for kw in ("safety", "prohibited", "blocked", "policy")
        ):
            return (
                f"生图请求触发安全过滤拦截（HTTP 400）。请调整 prompt 或参考图后重试。详情：{message}"
            )
        if code == 400:
            return f"Gemini API 请求参数错误（HTTP 400）。详情：{message}"
        if code is not None and 500 <= int(code) < 600:
            return (
                f"Google Gemini 服务暂时不可用（HTTP {code}），请稍后重试。详情：{message}"
            )
        return f"Gemini API 调用失败（HTTP {code}）：{message}"

    if isinstance(exc, (TimeoutError, httpx2.TimeoutException)):
        return (
            f"图片生成请求超时（超过 {timeout_seconds} 秒）。"
            f"可稍后重试，或降低分辨率至 `1K`，或通过 `{ENV_TIMEOUT}` 调大超时时间。"
        )

    if isinstance(exc, httpx2.HTTPError):
        return f"访问 Gemini API 时发生网络错误：{exc}。请检查网络连接或代理设置。"

    if isinstance(exc, OSError):
        return f"网络或本地文件 IO 异常：{exc}"

    return f"调用 Gemini 生图服务发生未预期异常（{type(exc).__name__}）：{exc}"


def _generate_image_sync(
    *,
    api_key: str,
    model: str,
    timeout_seconds: int,
    prompt: str,
    aspect_ratio: str,
    image_size: str,
    reference_parts: list[types.Part],
) -> tuple[bytes, str]:
    """Execute the synchronous google-genai generate_content request."""
    client = _create_genai_client(api_key=api_key, timeout_seconds=timeout_seconds)
    contents: Any = prompt if not reference_parts else [*reference_parts, prompt]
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
    return _extract_image_from_response(response)


@mcp.tool()
async def generate_image(
    prompt: str,
    output_path: str,
    aspect_ratio: str = "16:9",
    image_size: str = "1K",
    reference_image_paths: list[str] | None = None,
) -> str:
    """使用 Google Nano Banana 3（默认 `gemini-nano-banana-3`）生成或编辑图片并直接保存到本地。

    【重要路由与扣费策略——调用前必须遵守】
    - 策略 A（内置额度耗尽兜底——必须先询问并提醒扣费）：若当前 Agent 环境自带生图工具且用户未指定使用本 MCP，
      请优先尝试内置生图；当内置生图额度用完、限流或不可用，但任务仍需要配图时，严禁静默调用本工具。
      必须先询问用户：“内置生图额度已用尽，是否改用 `gemini-image-mcp`（Nano Banana 3）继续生图？”，
      并明确提醒将扣除用户的 Gemini API 付费/赠金额度及预估费用（`1K` ≈ $0.034/张，`2K` ≈ $0.050/张，`4K` ≈ $0.113/张），
      获得用户同意后再调用。
    - 策略 B（用户显式指定——直接执行）：当用户明确要求使用本 MCP、Gemini API 或 Nano Banana 3 生图时，
      无需重复确认，直接调用本工具。
    - 策略 C（默认省费与出图质量）：除非用户明确要求高清，否则默认使用 `image_size="1K"`；
      调用前请自动将中文或简短需求润色为细节丰富的高质量英文 `prompt`。

    Args:
        prompt: 高质量英文画面描述词（主体、风格、构图、光线、材质、色彩等）。
        output_path: 图片保存路径（支持相对与绝对路径，不存在的父目录会自动递归创建）。
        aspect_ratio: 画幅比例，默认 `"16:9"`；支持 `"1:1"`, `"16:9"`, `"9:16"`, `"4:3"`, `"3:4"`, `"3:2"`, `"2:3"`。
        image_size: 分辨率档位，默认 `"1K"`（自动转大写）；仅允许 `"1K"`, `"2K"`, `"4K"`。
        reference_image_paths: 可选本地参考图路径列表，用于图像编辑、风格参考或角色一致性生成。

    Returns:
        不含 Base64 的简洁结构化文本摘要（含绝对路径、模型、分辨率、画幅、MIME、文件大小 KB 与预估费用）。
    """
    cleaned_prompt = prompt.strip()
    if not cleaned_prompt:
        raise ToolError("`prompt` 不能为空，请提供高质量的英文画面描述词。")

    cleaned_output = output_path.strip()
    if not cleaned_output:
        raise ToolError("`output_path` 不能为空，请指定图片保存路径。")

    resolved_output = Path(cleaned_output).expanduser().resolve()
    if resolved_output.exists() and resolved_output.is_dir():
        raise ToolError(
            f"`output_path` 指向的是已存在的目录：`{resolved_output}`，请提供包含文件名的路径。"
        )

    normalized_ratio = _normalize_aspect_ratio(aspect_ratio)
    normalized_size = _normalize_image_size(image_size)
    reference_parts = _load_reference_images(reference_image_paths)
    api_key = _get_api_key()
    model = _get_model_name()
    timeout_seconds = _get_timeout_seconds()

    logger.info(
        "Generating image with model=%s size=%s ratio=%s refs=%d output=%s",
        model,
        normalized_size,
        normalized_ratio,
        len(reference_parts),
        resolved_output,
    )

    try:
        image_bytes, mime_type = await anyio.to_thread.run_sync(
            lambda: _generate_image_sync(
                api_key=api_key,
                model=model,
                timeout_seconds=timeout_seconds,
                prompt=cleaned_prompt,
                aspect_ratio=normalized_ratio,
                image_size=normalized_size,
                reference_parts=reference_parts,
            )
        )
    except ToolError:
        raise
    except Exception as exc:
        logger.error("Image generation failed: %s", exc)
        raise ToolError(_format_api_error(exc, model, timeout_seconds)) from exc

    try:
        resolved_output.parent.mkdir(parents=True, exist_ok=True)
        resolved_output.write_bytes(image_bytes)
    except OSError as exc:
        logger.error("Failed to save image to %s: %s", resolved_output, exc)
        raise ToolError(f"保存图片到 `{resolved_output}` 失败：{exc}") from exc

    size_kb = len(image_bytes) / 1024
    estimated_cost = ESTIMATED_COST_USD[normalized_size]

    lines = [
        "图片生成成功（已直接写入本地文件，未返回 Base64 以保护上下文）。",
        f"- 保存路径：{resolved_output}",
        f"- 调用模型：{model}",
        f"- 分辨率 / 画幅：{normalized_size} / {normalized_ratio}",
        f"- MIME 类型：{mime_type}",
        f"- 文件大小：{size_kb:.1f} KB",
        f"- 预估费用：${estimated_cost:.3f} USD（参考单价，以 Google 账单为准）",
    ]
    if reference_parts:
        lines.append(f"- 参考图数量：{len(reference_parts)}")
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for transport selection."""
    parser = argparse.ArgumentParser(
        description="Universal MCP Server for Gemini Nano Banana 3 image generation."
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
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for starting the MCP server."""
    args = _parse_args(argv)
    if args.transport == "streamable-http":
        logger.info(
            "Starting gemini-image-mcp over streamable-http at http://%s:%d%s",
            args.host,
            args.port,
            args.path,
        )
        mcp.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
        )
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
