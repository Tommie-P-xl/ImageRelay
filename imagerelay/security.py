"""Filesystem safety, image format sniffing, atomic writes, and secret redaction."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_MAX_REF_IMAGES = 4
DEFAULT_MAX_REF_IMAGE_MB = 10.0
DEFAULT_MAX_REF_TOTAL_MB = 20.0

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"AQ\.[0-9A-Za-z\-_]{16,}"),
    re.compile(r"(?i)(Bearer\s+)[0-9A-Za-z\-._~+/]+=*"),
    re.compile(r"(?i)(x-goog-api-key[:=]\s*)[0-9A-Za-z\-._]+"),
    re.compile(r"(?i)(api[_-]?key[\"']?\s*[:=]\s*[\"']?)[0-9A-Za-z\-._]+"),
)

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_MIME_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/webp": (".webp",),
    "image/gif": (".gif",),
    "image/bmp": (".bmp",),
}


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Redact API keys, bearer tokens, and caller-provided secrets from text."""
    result = text
    for secret in extra_secrets:
        cleaned = secret.strip()
        if cleaned and len(cleaned) >= 6:
            result = result.replace(cleaned, "[REDACTED]")
    for idx, pattern in enumerate(_SECRET_PATTERNS):
        if idx < 2:
            result = pattern.sub("[REDACTED]", result)
        else:
            result = pattern.sub(r"\1[REDACTED]", result)
    return result


def is_loopback_host(host: str) -> bool:
    """Return True if host binds strictly to local loopback."""
    return host.strip().lower().strip("[]") in _LOOPBACK_HOSTS


def parse_allowed_dirs(env_value: str | None) -> list[Path]:
    """Parse allowed root directories split on ',' or ';' (safe for Windows drive letters)."""
    if not env_value or not env_value.strip():
        return []
    raw_items = re.split(r"[;,]", env_value)
    roots: list[Path] = []
    for item in raw_items:
        cleaned = item.strip()
        if cleaned:
            roots.append(Path(cleaned).expanduser().resolve(strict=False))
    return roots


def validate_path_within_allowed_dirs(
    path: Path, allowed_dirs: list[Path], label: str
) -> Path:
    """Resolve symlinks and verify path stays inside at least one allowed directory."""
    resolved = path.expanduser().resolve(strict=False)
    if not allowed_dirs:
        return resolved
    for root in allowed_dirs:
        if resolved.is_relative_to(root):
            return resolved
    allowed_str = ", ".join(str(d) for d in allowed_dirs)
    raise ToolError(
        f"{label} '{resolved}' is outside allowed directories ({allowed_str})."
    )


def _check_nearest_parent_writable(target: Path) -> None:
    """Verify the nearest existing parent directory exists as a dir and is writable."""
    candidate = target.parent
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            raise ToolError(f"Output directory has no accessible parent: '{target.parent}'.")
        candidate = parent
    if not candidate.is_dir():
        raise ToolError(f"Output parent path is not a directory: '{candidate}'.")
    if not os.access(candidate, os.W_OK):
        raise ToolError(f"Output directory is not writable: '{candidate}'.")


def validate_output_path(
    output_path: str,
    *,
    overwrite: bool,
    allow_overwrite_env: bool,
    allowed_dirs: list[Path],
) -> Path:
    """Validate destination path BEFORE making any paid API request."""
    cleaned = output_path.strip()
    if not cleaned:
        raise ToolError("output_path must not be empty.")
    if "\x00" in cleaned:
        raise ToolError("output_path contains invalid null byte.")

    raw_path = Path(cleaned)
    resolved = validate_path_within_allowed_dirs(raw_path, allowed_dirs, "output_path")

    if resolved.exists() and resolved.is_dir():
        raise ToolError(f"output_path points to an existing directory: '{resolved}'.")

    if resolved.exists() and not (overwrite or allow_overwrite_env):
        raise ToolError(
            f"Refusing to overwrite existing file '{resolved}'. "
            "Choose a new path or pass overwrite=true."
        )

    _check_nearest_parent_writable(resolved)
    return resolved


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write bytes atomically via same-directory temp file + fsync + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=".imagerelay_",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(data)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def sniff_image_mime(data: bytes) -> str | None:
    """Detect actual image MIME type from magic bytes (no external dependencies)."""
    if len(data) < 6:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    return None


def extension_matches_mime(path: Path, mime_type: str) -> bool:
    """Return True if path extension matches the sniffed image MIME (or has no suffix)."""
    suffix = path.suffix.lower()
    if not suffix:
        return True
    expected = _MIME_EXTENSIONS.get(mime_type)
    if expected is None:
        return True
    return suffix in expected


def load_reference_images(
    paths: list[str] | None,
    *,
    allowed_dirs: list[Path],
    max_count: int = DEFAULT_MAX_REF_IMAGES,
    max_file_bytes: int = int(DEFAULT_MAX_REF_IMAGE_MB * 1024 * 1024),
    max_total_bytes: int = int(DEFAULT_MAX_REF_TOTAL_MB * 1024 * 1024),
) -> list[tuple[bytes, str]]:
    """Validate count, allowed dirs, pre-read sizes, and magic bytes for reference images."""
    if not paths:
        return []
    if len(paths) > max_count:
        raise ToolError(
            f"Too many reference images ({len(paths)}). Maximum allowed: {max_count}."
        )

    loaded: list[tuple[bytes, str]] = []
    total_bytes = 0

    for raw_path in paths:
        cleaned = raw_path.strip()
        if not cleaned or "\x00" in cleaned:
            raise ToolError("reference_image_paths contains an empty or invalid path.")

        resolved = validate_path_within_allowed_dirs(
            Path(cleaned), allowed_dirs, "reference_image_path"
        )
        if not resolved.exists():
            raise ToolError(f"Reference image not found: '{resolved}'.")
        if not resolved.is_file():
            raise ToolError(f"Reference image path is not a file: '{resolved}'.")

        # Check size BEFORE reading into memory.
        try:
            file_size = resolved.stat().st_size
        except OSError as exc:
            raise ToolError(f"Cannot stat reference image '{resolved}': {exc}") from exc

        if file_size <= 0:
            raise ToolError(f"Reference image is empty: '{resolved}'.")
        if file_size > max_file_bytes:
            limit_mb = max_file_bytes / (1024 * 1024)
            raise ToolError(
                f"Reference image '{resolved.name}' exceeds per-file limit "
                f"({file_size / (1024 * 1024):.2f} MB > {limit_mb:.1f} MB)."
            )
        if total_bytes + file_size > max_total_bytes:
            limit_mb = max_total_bytes / (1024 * 1024)
            raise ToolError(
                f"Reference images exceed total size limit ({limit_mb:.1f} MB)."
            )

        try:
            data = resolved.read_bytes()
        except OSError as exc:
            raise ToolError(f"Failed to read reference image '{resolved}': {exc}") from exc

        mime_type = sniff_image_mime(data)
        if mime_type is None:
            raise ToolError(
                f"File '{resolved.name}' is not a valid supported image "
                "(magic-byte check failed; expected PNG/JPEG/WebP/GIF/BMP)."
            )

        total_bytes += len(data)
        loaded.append((data, mime_type))

    return loaded
