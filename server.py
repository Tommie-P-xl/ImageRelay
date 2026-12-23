"""Backward-compatible root entrypoint shim for ImageRelay.

Prefer ``imagerelay`` CLI or ``python -m imagerelay.server``.
This shim preserves compatibility for existing configurations invoking
``uv --directory <path> run python server.py``.
"""

from __future__ import annotations

from imagerelay.server import *  # noqa: F401, F403
from imagerelay.server import (  # noqa: F401
    close_genai_client,
    genai,
    generate_image,
    main,
    main_legacy,
    mcp,
)

if __name__ == "__main__":
    main()
