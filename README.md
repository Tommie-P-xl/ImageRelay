<div align="center">

# gemini-image-mcp

**Universal, production-grade MCP Server for Google Gemini Nano Banana 3 image generation with built-in cost guardrails.**

[![CI](https://github.com/Tommie-P-xl/gemini-image-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/Tommie-P-xl/gemini-image-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![MCP Standard](https://img.shields.io/badge/MCP-Standard%20%28v2%29-000000.svg)](https://modelcontextprotocol.io/)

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

## Overview

`gemini-image-mcp` is a standards-compliant Model Context Protocol (MCP) server powered by `mcp[cli]` v2 (`MCPServer`, formerly `FastMCP`) and the official `google-genai` SDK (`>=3.8.0`). By default, it calls Google **Nano Banana 3** (`gemini-nano-banana-3`) and writes generated images directly to disk—never polluting LLM context with Base64 blobs.

### Key Features

- **Universal Agent Harness Compatibility**: Zero vendor-specific bindings. Works out of the box with Antigravity, Claude Code, Claude Desktop, Cursor, Windsurf, Cline, and any standard MCP client.
- **Dual Transport Protocols**:
  - `stdio` (default) for local IDE / CLI MCP clients.
  - `streamable-http` (e.g., `--transport streamable-http --port 8765`) for remote or web-based Agent Harnesses.
- **Strict Protocol & Security Hygiene**:
  - Zero `stdout` pollution in `stdio` mode—all logs are routed exclusively to `stderr`.
  - No hardcoded secrets—API keys are read solely from `GEMINI_API_KEY` (with `.env.example` included).
  - Generated images are written directly to `output_path` (parent directories created automatically) and **never** returned as Base64.
- **Dual-Layer Routing & Cost Guardrails**:
  - **Protocol layer**: Embedded directly in MCP server `instructions` and tool docstrings (Policies A / B / C).
  - **Rule layer**: Ready-to-copy rule templates in [AGENT_RULES.en.md](./AGENT_RULES.en.md) and [AGENT_RULES.md](./AGENT_RULES.md).
- **Multimodal Reference Images & Actionable Errors**:
  - Supports `reference_image_paths` for image editing, style transfer, and character consistency.
  - 180-second default timeout with clear error diagnostics for missing keys, safety blocks, quota/spend cap limits, and invalid inputs.

---

## Installation Guide for AI Agents

Want your AI coding agent (Antigravity, Claude Code, Cursor, Windsurf, Cline, etc.) to install and configure `gemini-image-mcp` automatically? Paste the prompt below:

> **One-Line Prompt for Your Agent:**
> ```text
> Please install and configure gemini-image-mcp from https://github.com/Tommie-P-xl/gemini-image-mcp
> following the "Installation Guide for AI Agents" in its README.md.
> Verify with offline Mock tests, configure my MCP client with a YOUR_GEMINI_API_KEY placeholder
> (do NOT ask me to commit or hardcode any real key), and remind me to fill in my key afterwards.
> ```

### Step-by-Step Playbook (for AI Agents)

When installing this repository on behalf of a user, execute these steps in order:

1. **Check prerequisites**: Verify `git`, `uv`, and Python `>=3.11` are installed. If `uv` is missing, inform the user or install it using the official installer.
2. **Clone the repository** into a persistent local directory (e.g., `~/tools/gemini-image-mcp` or a directory chosen by the user):
   ```bash
   git clone https://github.com/Tommie-P-xl/gemini-image-mcp.git
   cd gemini-image-mcp
   ```
3. **Sync dependencies**:
   ```bash
   uv sync
   ```
4. **Run the offline Mock test suite** (consumes **zero** API quota):
   ```bash
   uv run pytest -v
   ```
   Confirm all tests pass before registering the server.
5. **Register the MCP server in the user's client configuration**:
   - Resolve the exact **absolute path** of the cloned `gemini-image-mcp` directory.
   - Insert the `gemini-image-mcp` entry using `command: "uv"` and `args: ["--directory", "<ABS_PATH>", "run", "python", "server.py"]` (see [Multi-Platform MCP Configurations](#multi-platform-mcp-configurations) below).
   - Set `"GEMINI_API_KEY": "YOUR_GEMINI_API_KEY"` as a placeholder unless the user explicitly provides a local-only secret path or environment variable reference. **NEVER** commit, echo into versioned files, or hardcode real API keys in the repository.
6. **Optional — Add routing rules & hand back**:
   - Offer to append [AGENT_RULES.en.md](./AGENT_RULES.en.md) (or [AGENT_RULES.md](./AGENT_RULES.md) for Chinese) into the user's global/project rules file (`CLAUDE.md`, `AGENTS.md`, `.cursorrules`, etc.).
   - Tell the user the exact config file path you updated, remind them to replace `YOUR_GEMINI_API_KEY` with their real Gemini API key, and prompt them to reload/restart their MCP client.

---

## Estimated Pricing Reference

| Resolution (`image_size`) | Estimated Cost (USD / image) | Notes |
| :---: | :---: | --- |
| `1K` | ≈ `$0.034` | **Default tier**, balanced quality & cost |
| `2K` | ≈ `$0.050` | High-resolution assets |
| `4K` | ≈ `$0.113` | Ultra-high-resolution output |

> Actual billing is determined by your Google AI Studio / Cloud invoice. Keep a Spend Cap enabled in Google AI Studio for safety.

## Environment Variables

| Variable | Required | Default | Description |
| --- | :---: | --- | --- |
| `GEMINI_API_KEY` | Yes | — | Your Google Gemini API Key |
| `GEMINI_IMAGE_MODEL` | No | `gemini-nano-banana-3` | Image model ID (override anytime for future upgrades) |
| `GEMINI_IMAGE_TIMEOUT_SECONDS` | No | `180` | Per-request timeout in seconds |

---

## Manual Quick Start

Requirements: Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Tommie-P-xl/gemini-image-mcp.git
cd gemini-image-mcp
uv sync

# Optional: create a local .env file for standalone debugging
cp .env.example .env
```

### Launch Modes

```bash
# Default stdio transport (recommended for local MCP clients)
uv run python server.py

# Streamable HTTP transport (default http://127.0.0.1:8765/mcp)
uv run python server.py --transport streamable-http --port 8765

# Custom bind host and endpoint path
uv run python server.py --transport streamable-http --host 0.0.0.0 --port 8765 --path /mcp
```

> Note: In `mcp[cli]` v2, `FastMCP` was renamed to `MCPServer` (`from mcp.server.mcpserver import MCPServer as FastMCP`). This project natively targets the v2 SDK.

---

## Tool Specification: `generate_image`

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `prompt` | `str` | Yes | — | High-quality English visual description |
| `output_path` | `str` | Yes | — | Destination file path (parent directories auto-created) |
| `aspect_ratio` | `str` | No | `"16:9"` | One of `"1:1"`, `"16:9"`, `"9:16"`, `"4:3"`, `"3:4"`, `"3:2"`, `"2:3"` |
| `image_size` | `str` | No | `"1K"` | Uppercased automatically; allowed: `"1K"`, `"2K"`, `"4K"` |
| `reference_image_paths` | `list[str] \| None` | No | `None` | Local reference image paths for editing, style, or character consistency |

---

## Multi-Platform MCP Configurations

> Replace `/path/to/gemini-image-mcp` with your cloned repository's absolute path, and replace `YOUR_GEMINI_API_KEY` with your real key. On Windows JSON configs, escape backslashes (e.g., `C:\\path\\to\\gemini-image-mcp`).

### 1. Antigravity (`mcp_config.json`)

```json
{
  "mcpServers": {
    "gemini-image-mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/gemini-image-mcp",
        "run",
        "python",
        "server.py"
      ],
      "env": {
        "GEMINI_API_KEY": "YOUR_GEMINI_API_KEY",
        "GEMINI_IMAGE_MODEL": "gemini-nano-banana-3"
      }
    }
  }
}
```

### 2. Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "gemini-image-mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/gemini-image-mcp",
        "run",
        "python",
        "server.py"
      ],
      "env": {
        "GEMINI_API_KEY": "YOUR_GEMINI_API_KEY"
      }
    }
  }
}
```

### 3. Claude Code (CLI / `.mcp.json`)

```bash
claude mcp add gemini-image-mcp \
  -e GEMINI_API_KEY=YOUR_GEMINI_API_KEY \
  -- uv --directory /path/to/gemini-image-mcp run python server.py
```

### 4. Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "gemini-image-mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/gemini-image-mcp",
        "run",
        "python",
        "server.py"
      ],
      "env": {
        "GEMINI_API_KEY": "YOUR_GEMINI_API_KEY"
      }
    }
  }
}
```

### 5. Generic `stdio` & Streamable HTTP Harnesses

- **Generic `stdio` Harness**:
  - Command: `uv`
  - Args: `["--directory", "/path/to/gemini-image-mcp", "run", "python", "server.py"]`
  - Env: `{"GEMINI_API_KEY": "YOUR_GEMINI_API_KEY"}`
- **Streamable HTTP Client** (start the server with `uv run python server.py --transport streamable-http --port 8765`):

```json
{
  "mcpServers": {
    "gemini-image-mcp": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

---

## Routing Rules Templates

Copy the three policies from [AGENT_RULES.en.md](./AGENT_RULES.en.md) (English) or [AGENT_RULES.md](./AGENT_RULES.md) (中文) into your Agent Harness rules file (`CLAUDE.md`, `AGENTS.md`, `.cursorrules`, Antigravity Rules) to enforce:
- **Policy A**: Ask and warn about estimated Gemini API charges before falling back when built-in image quota runs out.
- **Policy B**: Execute immediately when the user explicitly requests `gemini-image-mcp`, Gemini API, or Nano Banana 3.
- **Policy C**: Default to `1K` resolution and refine prompts into detailed English descriptions.

## Testing (Offline Mock, Zero Quota Cost)

```bash
uv run pytest -v
```

## Security & Privacy

- Never commit `.env` or paste real API keys into tracked files (`.gitignore` excludes `.env` and `.env.*`).
- All logs go exclusively to `stderr` to maintain clean JSON-RPC `stdio` streams.
- Report bugs or security issues via [GitHub Issues](https://github.com/Tommie-P-xl/gemini-image-mcp/issues).

## License

Released under the [MIT License](./LICENSE).
