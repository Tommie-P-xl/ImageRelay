<div align="center">
  <img src="assets/banner.webp"
       alt="ImageRelay — Image Generation, Without Context Bloat"
       width="100%">
</div>

<div align="center">

**A lightweight, token-efficient image generation bridge for AI agents, with cost guardrails and context-safe file delivery.**

*Generate images. Save locally. Keep your agent context lean.*

[![CI](https://github.com/Tommie-P-xl/ImageRelay/actions/workflows/ci.yml/badge.svg)](https://github.com/Tommie-P-xl/ImageRelay/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/Protocol-MCP%20v2-0F172A.svg)](https://modelcontextprotocol.io/)

<p>
  <a href="./README.md">
    <img src="https://img.shields.io/badge/Language-English%20%E2%9C%93-2563EB?style=for-the-badge" alt="English (Active)" />
  </a>
  <a href="./README.zh-CN.md">
    <img src="https://img.shields.io/badge/%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-6B7280?style=for-the-badge" alt="Switch to Simplified Chinese" />
  </a>
</p>

**English** | [简体中文](./README.zh-CN.md)

</div>

---

## Why ImageRelay

Calling an image generation API directly from an AI agent often wastes context window tokens in three places: verbose tool instructions, duplicated routing rules across schemas/prompts, and huge Base64 image blobs returned inside tool results.

**ImageRelay** keeps the bridge minimal:

- **Direct-to-disk delivery** — images are written atomically to local storage; Base64 data is never returned to the agent.
- **Minimal context footprint** — exposes a single tool (`generate_image`), drops redundant `outputSchema` / duplicate `structuredContent`, and returns a compact 3-field JSON summary.
- **Server-enforced guardrails** — SQLite-backed daily image/spend caps, per-request cost caps, resolution caps, and concurrency limits run *before* calling the paid API.

> **Important scope note:** ImageRelay reduces **AI Agent context Token overhead**—it does **not** reduce Google Gemini image generation API pricing proportionally. Actual savings depend on your Harness, model tokenizer, caching, and tool-loading strategy.

## Core Features

- **Single focused MCP tool (`generate_image`)** for both text-to-image generation and reference-image editing (`reference_image_paths`).
- **Dual transports**: `stdio` (default, strict `stderr` logging) and `streamable-http` (loopback default, optional Bearer auth + directory allowlist for non-loopback hosts).
- **Atomic filesystem safety**: optional `IMAGERELAY_ALLOWED_DIRS` with symlink resolution, overwrite protection (`overwrite=false` by default), pre-read reference size caps, and magic-byte image validation.
- **Internal live pricing lookup & default fallback**: checks the public LiteLLM model pricing catalog inside the MCP server (with a 24h local cache and **zero** extra Agent tokens), falling back to built-in model/default rates (`1K` ≈ `$0.0336`, `2K` ≈ `$0.0504`, `4K` ≈ `$0.1130`) whenever offline or unavailable.
- **No silent duplicate charges**: `google-genai` retries are explicitly disabled (`attempts=1`); timeouts/5xx calls are marked `uncertain` and stay counted against the local daily budget.
- **Usage observability**: extracts `usage_metadata` (or `null` when absent), logs structured telemetry to `stderr`, and optionally writes JSONL stats (`IMAGERELAY_STATS_LOG`).

## Architecture

```text
AI Agent Harness  ──(MCP: stdio / Streamable HTTP)──▶  ImageRelay  ──(v1beta, retries=1)──▶  Gemini Image API
       ▲                                                    │
       └────── compact JSON {path, size, estimated_usd} ────┴──(atomic write + fsync)──▶  Local Image File
```

- **Brand vs protocol**: `ImageRelay` is the project brand; MCP is the transport protocol. The current backend uses Google's Gemini image API (`gemini-nano-banana-3` by default, overridable via `GEMINI_IMAGE_MODEL`), keeping the interface decoupled from a single model name.
- **Local vs remote paths**: In `streamable-http` mode, returned `path` values refer to the **server's filesystem**, not the remote client's disk.

## Token Benchmark

Measured offline via real interactive MCP `stdio` handshakes (`initialize` + `tools/list`) using `tiktoken==0.14.0` (`o200k_base`, `cl100k_base`) with compact JSON serialization (`ensure_ascii=False, separators=(',', ':')`) and **no prompt caching or lazy tool loading assumed**.

### Before (`gemini-image-mcp v0.1.0`) vs After (`ImageRelay v0.2.0`) — `o200k_base`

| Component | Baseline (v0.1.0) | ImageRelay (v0.2.0) | Saved | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Server Instructions | 436 | 113 | +323 | +74.1% |
| Tool Description | 573 | 151 | +422 | +73.6% |
| Full Tool JSON Schema (`outputSchema`: `True` → `False`) | 738 | 271 | +467 | +63.3% |
| Simulated Success Result | 103 | 24 | +79 | +76.7% |
| Simulated Error Result | 55 | 21 | +34 | +61.8% |
| Single Call Arguments | 38 | 38 | +0 | +0.0% |
| Optional Agent Rules (EN) | 518 | 194 | +324 | +62.5% |
| Optional Agent Rules (ZH) | 582 | 247 | +335 | +57.6% |
| **Subtotal (MCP metadata + 1 call + success)** | **1,315** | **446** | **+869** | **+66.1%** |
| **Total incl. optional EN rules** | **1,833** | **640** | **+1,193** | **+65.1%** |

> On `cl100k_base`, the subtotal drops from **1,584 → 442 (-72.1%)**, and including optional EN rules from **2,098 → 636 (-69.7%)**. See full data and Skill+CLI reference comparison in [benchmarks/report.md](./benchmarks/report.md) and [benchmarks/report.json](./benchmarks/report.json).

**Benchmark limitations:** `tiktoken` counts are reproducible open-source approximations—do **not** equate them to exact Claude or Gemini proprietary tokenizer counts. Real Harness totals vary with system-prompt framing, caching, and lazy tool discovery.

## Quick Start

Requirements: Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Tommie-P-xl/ImageRelay.git
cd ImageRelay
uv sync

# Optional: local standalone testing
cp .env.example .env
# Edit .env and set GEMINI_API_KEY
```

Run directly:

```bash
# Default stdio transport
uv run imagerelay

# Streamable HTTP (local loopback only by default: http://127.0.0.1:8765/mcp)
uv run imagerelay --transport streamable-http --port 8765

# Non-loopback HTTP (requires IMAGERELAY_ALLOWED_DIRS + Bearer auth token)
IMAGERELAY_ALLOWED_DIRS=/srv/images IMAGERELAY_HTTP_TOKEN=YOUR_TOKEN \
  uv run imagerelay --transport streamable-http --host 0.0.0.0 --port 8765
```

## AI Agent Installation Prompt

Paste this prompt into your AI coding agent to install and verify ImageRelay automatically:

```text
Install and configure ImageRelay from https://github.com/Tommie-P-xl/ImageRelay:
1. Verify git, uv, and Python >=3.11 are available.
2. Clone the repository into a persistent folder and run `uv sync`.
3. Run `uv run pytest -v` (offline mocks, zero API cost) to confirm everything passes.
4. Register the `imagerelay` MCP server in my client config using `uv --directory <ABS_PATH> run imagerelay` and a `YOUR_GEMINI_API_KEY` placeholder (never hardcode or commit a real key).
5. Optionally offer to add AGENT_RULES.en.md into my rules file, then tell me where to fill in my GEMINI_API_KEY and reload the client.
```

## Client Configurations

Replace `/path/to/ImageRelay` with your cloned absolute path and `YOUR_GEMINI_API_KEY` with your real key. On Windows JSON files, escape backslashes (`C:\\path\\to\\ImageRelay`).

### Standard `stdio` Config (Claude Desktop, Cursor, Antigravity, Windsurf, Cline, Generic MCP)

Most MCP clients share the exact same `mcpServers` JSON structure:

```json
{
  "mcpServers": {
    "imagerelay": {
      "command": "uv",
      "args": ["--directory", "/path/to/ImageRelay", "run", "imagerelay"],
      "env": {
        "GEMINI_API_KEY": "YOUR_GEMINI_API_KEY",
        "GEMINI_IMAGE_MODEL": "gemini-nano-banana-3"
      }
    }
  }
}
```

| Client | Typical Config Location / Setup |
| --- | --- |
| **Claude Desktop** | `claude_desktop_config.json` (use `mcpServers` block above) |
| **Claude Code** | `claude mcp add imagerelay -e GEMINI_API_KEY=YOUR_GEMINI_API_KEY -- uv --directory /path/to/ImageRelay run imagerelay` |
| **Codex** | `codex mcp add imagerelay --env GEMINI_API_KEY=YOUR_GEMINI_API_KEY -- uv --directory /path/to/ImageRelay run imagerelay` (or `[mcp_servers.imagerelay]` in `~/.codex/config.toml`) |
| **Cursor** | `.cursor/mcp.json` or global Cursor MCP settings |
| **Antigravity** | `~/.gemini/config/mcp_config.json` |
| **Windsurf** | Windsurf MCP config (`mcp_config.json`) |
| **Cline** | Cline MCP settings (`cline_mcp_settings.json`) |
| **Generic Streamable HTTP** | `{"mcpServers":{"imagerelay":{"url":"http://127.0.0.1:8765/mcp"}}}` (add `Authorization: Bearer <TOKEN>` when enabled) |

### Migrating from `gemini-image-mcp`

- Existing GitHub links redirect automatically from `Tommie-P-xl/gemini-image-mcp` to `Tommie-P-xl/ImageRelay`.
- Update your remote URL if cloned earlier: `git remote set-url origin https://github.com/Tommie-P-xl/ImageRelay.git`.
- Legacy `python server.py` and the deprecated `gemini-image-mcp` CLI alias still work with a stderr migration notice; prefer `uv run imagerelay` and server key `imagerelay`.
- New runtime env vars use the `IMAGERELAY_*` prefix; `GEMINI_API_KEY`, `GEMINI_IMAGE_MODEL`, and `GEMINI_IMAGE_TIMEOUT_SECONDS` remain unchanged.

## Tool Parameters: `generate_image`

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `prompt` | `str` | Yes | — | Concise visual description (English recommended) |
| `output_path` | `str` | Yes | — | Destination path (parent directories created automatically) |
| `aspect_ratio` | `str` | No | `"16:9"` | `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3` |
| `image_size` | `str` | No | `"1K"` | `1K`, `2K`, or `4K` (auto-uppercased) |
| `reference_image_paths` | `list[str] \| None` | No | `None` | Local reference image paths for editing or style reference |
| `overwrite` | `bool` | No | `false` | Allow replacing an existing file at `output_path` |

**Default compact return payload:**

```json
{"path":"/project/assets/desk.png","size":"1K","estimated_usd":0.0336}
```

Set `IMAGERELAY_VERBOSE_RESPONSE=true` to include `model`, `aspect_ratio`, `mime_type`, `bytes`, `latency_ms`, `usage`, and `pricing_basis`.

## Cost Guardrails & Security

| Variable | Default | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(required)* | Gemini API key (never returned, logged, or committed) |
| `GEMINI_IMAGE_MODEL` | `gemini-nano-banana-3` | Active model ID |
| `GEMINI_IMAGE_TIMEOUT_SECONDS` | `180` | Per-request timeout (seconds) |
| `IMAGERELAY_ALLOWED_DIRS` | *(unset in stdio)* | Comma- or semicolon-separated allowed root directories (required for non-loopback HTTP) |
| `IMAGERELAY_ALLOW_OVERWRITE` | `false` | Global fallback to allow overwriting existing files |
| `IMAGERELAY_MAX_REF_IMAGES` / `_IMAGE_MB` / `_TOTAL_MB` | `4` / `10` / `20` | Reference image count and pre-read size limits |
| `IMAGERELAY_PRICING_LIVE_LOOKUP` / `_TTL_SECONDS` | `true` / `86400` | Internal live model pricing lookup (24h local cache) with automatic fallback to built-in defaults; zero Agent token cost |
| `IMAGERELAY_PRICING_URL` / `_CACHE` | LiteLLM JSON / `~/.imagerelay/pricing_cache.json` | Override pricing catalog URL or local cache path |
| `IMAGERELAY_MAX_RESOLUTION` | `4K` | Max allowed tier (`1K`, `2K`, `4K`) |
| `IMAGERELAY_MAX_COST_PER_REQUEST_USD` | `0.25` | Per-request estimated cost cap (`0` disables) |
| `IMAGERELAY_DAILY_MAX_IMAGES` / `_USD` | `50` / `2.00` | UTC-day local estimated budget caps (`0` disables) |
| `IMAGERELAY_MAX_CONCURRENT` | `2` | Max concurrent in-flight API calls (`0` disables) |
| `IMAGERELAY_BUDGET_DB` | `~/.imagerelay/budget.sqlite3` | Local SQLite WAL ledger |
| `IMAGERELAY_STATS_LOG` | *(unset)* | Optional JSONL telemetry log path |
| `IMAGERELAY_HTTP_TOKEN` | *(unset)* | Bearer token required for non-loopback HTTP binding |

> **Important:** Local budget caps track *estimated* output-token costs and are **not** a substitute for an official Google AI Studio / Cloud Billing Spend Cap. Optional harness routing rules are in [AGENT_RULES.en.md](./AGENT_RULES.en.md) and [AGENT_RULES.md](./AGENT_RULES.md).

## Testing & Development

```bash
# Run offline unit, security, budget, concurrency, and stdio protocol tests
uv run pytest -v

# Reproduce the Token Benchmark against the saved v0.1.0 baseline
uv run python benchmarks/token_benchmark.py
```

CI runs automatically on both `ubuntu-latest` and `windows-latest` via GitHub Actions. All default tests run offline with zero API charges.

## License

Released under the [MIT License](./LICENSE).
