"""ImageRelay: Lightweight, token-efficient image generation bridge for AI agents."""

from __future__ import annotations

__version__ = "0.2.0"

from .server import generate_image, main, main_legacy, mcp

__all__ = ["__version__", "mcp", "generate_image", "main", "main_legacy"]
