<div align="center">

# gemini-image-mcp

**通用、生产级、内置费用风控的 Google Gemini Nano Banana 3 图片生成 MCP Server**

[![CI](https://github.com/Tommie-P-xl/gemini-image-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/Tommie-P-xl/gemini-image-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![MCP Standard](https://img.shields.io/badge/MCP-Standard%20%28v2%29-000000.svg)](https://modelcontextprotocol.io/)

<p>
  <a href="./README.md">
    <img src="https://img.shields.io/badge/Language-English-6B7280?style=for-the-badge" alt="Switch to English" />
  </a>
  <a href="./README.zh-CN.md">
    <img src="https://img.shields.io/badge/%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87%20%E2%9C%93-2563EB?style=for-the-badge" alt="简体中文（当前）" />
  </a>
</p>

[English](./README.md) | **简体中文**

</div>

---

## 项目简介

`gemini-image-mcp` 是一个严格遵循 MCP（Model Context Protocol）规范的图片生成服务端，基于 `mcp[cli]` v2（`MCPServer` / 原 `FastMCP`）与新版 `google-genai` SDK（`>=3.8.0`）构建，默认调用 Google **Nano Banana 3**（`gemini-nano-banana-3`）。生成的图片直接落盘，**绝不**将 Base64 内容返回给大模型。

### 核心特性

- **通用 Agent Harness 兼容**：无任何客户端私有绑定，无缝接入 Antigravity、Claude Code、Claude Desktop、Cursor、Windsurf、Cline 及任意标准 MCP 客户端。
- **双传输协议**：
  - 默认 `stdio`（本地 CLI / IDE 接入标准）。
  - 可选 `streamable-http`（远程 / Web 型 Agent Harness 接入，如 `--transport streamable-http --port 8765`）。
- **严格协议与安全规范**：
  - `stdio` 模式下严禁向 `stdout` 输出任何日志或调试信息，所有日志统一写入 `stderr`。
  - 严禁硬编码 API Key，仅从环境变量 `GEMINI_API_KEY` 读取（附 `.env.example`）。
  - 图片二进制直接写入 `output_path`（自动递归创建父目录），**绝不**返回 Base64，防止撑爆上下文。
- **双层路由与扣费风控**：
  - **协议层**：内置于 Server `instructions` 与 `generate_image` 工具 docstring（策略 A / B / C）。
  - **规则层**：配套 [AGENT_RULES.md](./AGENT_RULES.md)（中文）与 [AGENT_RULES.en.md](./AGENT_RULES.en.md)（英文）规则模板，可一键复制到各大 Agent Harness。
- **多模态参考图 & 健壮异常处理**：
  - 支持 `reference_image_paths` 进行图像编辑、风格参考或角色一致性生成。
  - 默认 180 秒请求超时，对缺少 Key、安全过滤拦截、额度不足 / Spend Cap、参数错误等返回清晰易懂的中文提示。

---

## 给 AI Agent 的安装指南

如果你想让你的 AI 编程助手（Antigravity、Claude Code、Cursor、Windsurf、Cline 等）自动完成安装和配置，只需把下面这句话发给它：

> **一键发给 Agent 的提示词：**
> ```text
> 请参考 https://github.com/Tommie-P-xl/gemini-image-mcp 的 README.zh-CN.md 中
> “给 AI Agent 的安装指南”，帮我克隆安装并配置 gemini-image-mcp。
> 用离线 Mock 测试验证通过，配置文件中 GEMINI_API_KEY 使用 YOUR_GEMINI_API_KEY 占位符
> （不要硬编码或提交任何真实密钥），最后告诉我配置文件路径并提醒我填入 Key。
> ```

### 标准化安装步骤（供 AI Agent 逐步执行）

当 AI Agent 代表用户安装本仓库时，请严格按以下顺序执行：

1. **检查前置环境**：确认本地已安装 `git`、`uv` 与 Python `>=3.11`。若缺少 `uv`，请提示用户或按官方方式安装。
2. **克隆仓库**到一个长期保留的目录（如 `~/tools/gemini-image-mcp` 或用户指定路径）：
   ```bash
   git clone https://github.com/Tommie-P-xl/gemini-image-mcp.git
   cd gemini-image-mcp
   ```
3. **安装依赖**：
   ```bash
   uv sync
   ```
4. **运行离线 Mock 测试自检**（**不消耗**任何真实 API 额度）：
   ```bash
   uv run pytest -v
   ```
   确认全部测试通过后再写入客户端配置。
5. **写入 MCP 客户端配置**：
   - 获取克隆目录的真实**绝对路径**。
   - 在目标客户端配置中添加 `gemini-image-mcp` 条目，使用 `command: "uv"`、`args: ["--directory", "<绝对路径>", "run", "python", "server.py"]`（详见下方[多平台 MCP 配置示例](#多平台-mcp-配置示例)）。
   - `GEMINI_API_KEY` 默认写入占位符 `"YOUR_GEMINI_API_KEY"`。**严禁**将用户的真实 API Key 硬编码或提交到任何受版本控制的文件中。
6. **（可选）同步规则模板并反馈用户**：
   - 询问或帮助用户将 [AGENT_RULES.md](./AGENT_RULES.md)（或英文版 [AGENT_RULES.en.md](./AGENT_RULES.en.md)）合并到其全局/项目规则文件（如 `CLAUDE.md`、`AGENTS.md`、`.cursorrules`）。
   - 向用户汇报已修改的配置文件路径，提醒其将 `YOUR_GEMINI_API_KEY` 替换为真实密钥并重载/重启 MCP 客户端。

---

## 预估参考单价

| 分辨率档位 (`image_size`) | 预估单价（USD / 张） | 说明 |
| :---: | :---: | --- |
| `1K` | ≈ `$0.034` | **默认档位**，兼顾质量与成本 |
| `2K` | ≈ `$0.050` | 高清配图 |
| `4K` | ≈ `$0.113` | 超高清大图 |

> 实际费用以 Google AI Studio / Cloud 账单为准，建议在 Google AI Studio 中开启 Spend Cap 消费上限。

## 环境变量

| 变量名 | 必填 | 默认值 | 说明 |
| --- | :---: | --- | --- |
| `GEMINI_API_KEY` | 是 | 无 | Google Gemini API Key |
| `GEMINI_IMAGE_MODEL` | 否 | `gemini-nano-banana-3` | 生图模型 ID（可随时覆盖以平滑升级） |
| `GEMINI_IMAGE_TIMEOUT_SECONDS` | 否 | `180` | 单次请求超时时间（秒） |

---

## 手动快速安装与启动

环境要求：Python 3.11+、[`uv`](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/Tommie-P-xl/gemini-image-mcp.git
cd gemini-image-mcp
uv sync

# （可选）本地独立调试时创建 .env
cp .env.example .env
# 编辑 .env 填入你的 GEMINI_API_KEY
```

### 启动方式

```bash
# 默认 stdio 模式（推荐供本地 MCP 客户端自动拉起）
uv run python server.py

# Streamable HTTP 模式（默认 http://127.0.0.1:8765/mcp）
uv run python server.py --transport streamable-http --port 8765

# 自定义绑定地址与路径
uv run python server.py --transport streamable-http --host 0.0.0.0 --port 8765 --path /mcp
```

> 说明：`mcp[cli]` v2 中 `FastMCP` 已重命名为 `MCPServer`（`from mcp.server.mcpserver import MCPServer as FastMCP`）。本服务已原生适配 v2 SDK。

---

## 工具参数：`generate_image`

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `prompt` | `str` | 是 | — | 高质量英文画面描述词 |
| `output_path` | `str` | 是 | — | 图片保存路径（自动递归创建父目录） |
| `aspect_ratio` | `str` | 否 | `"16:9"` | 支持 `"1:1"`、`"16:9"`、`"9:16"`、`"4:3"`、`"3:4"`、`"3:2"`、`"2:3"` |
| `image_size` | `str` | 否 | `"1K"` | 自动转大写，仅允许 `"1K"`、`"2K"`、`"4K"` |
| `reference_image_paths` | `list[str] \| None` | 否 | `None` | 本地参考图路径列表（图像编辑 / 风格参考 / 角色一致性） |

---

## 多平台 MCP 配置示例

> 以下示例均使用 `/path/to/gemini-image-mcp` 与 `YOUR_GEMINI_API_KEY` 占位符，请替换为你的实际绝对路径和真实 Key。Windows JSON 中请注意双反斜杠转义（例如 `C:\\path\\to\\gemini-image-mcp`）。

### 1. Antigravity（`mcp_config.json`）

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

### 2. Claude Desktop（`claude_desktop_config.json`）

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

### 3. Claude Code（CLI / `.mcp.json`）

```bash
claude mcp add gemini-image-mcp \
  -e GEMINI_API_KEY=YOUR_GEMINI_API_KEY \
  -- uv --directory /path/to/gemini-image-mcp run python server.py
```

或在项目根目录 `.mcp.json` 中写入与 Claude Desktop 相同的 JSON 配置。

### 4. Cursor（`.cursor/mcp.json`）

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

### 5. 通用 `stdio` Harness 与 Streamable HTTP 接入

- **通用 `stdio` Harness**：
  - Command: `uv`
  - Args: `["--directory", "/path/to/gemini-image-mcp", "run", "python", "server.py"]`
  - Env: `{"GEMINI_API_KEY": "YOUR_GEMINI_API_KEY"}`
- **Streamable HTTP 客户端**（先运行 `uv run python server.py --transport streamable-http --port 8765`）：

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

## 配合规则模板使用

将 [AGENT_RULES.md](./AGENT_RULES.md)（中文）或 [AGENT_RULES.en.md](./AGENT_RULES.en.md)（英文）中的三条策略复制到你的全局或项目规则文件（如 Antigravity Rules、`CLAUDE.md`、`AGENTS.md`、`.cursorrules`），即可跨项目稳定触发：
- **策略 A**：内置生图额度耗尽时先主动询问并提醒 Gemini API 扣费与预估单价。
- **策略 B**：用户显式指定本 MCP / Gemini API / Nano Banana 3 时直接执行。
- **策略 C**：默认使用 `1K` 省费档位并自动将需求润色为高质量英文 `prompt`。

## 运行测试（离线 Mock，不消耗真实额度）

```bash
uv run pytest -v
```

## 安全与隐私说明

- 切勿提交 `.env` 或将真实 API Key 写入任何受版本控制的文件（`.gitignore` 已自动忽略 `.env` 与 `.env.*`）。
- 所有运行日志统一输出到 `stderr`，确保 `stdio` JSON-RPC 通信流纯净无污染。
- 如有问题或安全建议，请通过 [GitHub Issues](https://github.com/Tommie-P-xl/gemini-image-mcp/issues) 反馈。

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
