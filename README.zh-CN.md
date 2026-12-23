<div align="center">
  <img src="assets/banner.webp"
       alt="ImageRelay — 生成图片，直接落盘，让 Agent 上下文保持轻量"
       width="100%">
</div>

<div align="center">

**面向 AI Agent 的轻量级、低 Token 开销图像生成桥梁，支持费用保护与上下文安全的文件交付。**

*生成图片，直接落盘，让 Agent 上下文保持轻量。*

[![CI](https://github.com/Tommie-P-xl/ImageRelay/actions/workflows/ci.yml/badge.svg)](https://github.com/Tommie-P-xl/ImageRelay/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/Protocol-MCP%20v2-0F172A.svg)](https://modelcontextprotocol.io/)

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

## 为什么需要 ImageRelay

让 AI Agent 直接调用图像生成 API，通常会在三个地方浪费宝贵的上下文 Token：冗长的工具说明、在多处重复的路由规则，以及被直接塞回对话上下文的巨型 Base64 图片数据。

**ImageRelay** 坚持极简与克制：

- **图片直接落盘** — 生成结果通过原子写入保存到本地磁盘，绝不向 Agent 返回 Base64。
- **极低上下文开销** — 默认只暴露一个核心工具 `generate_image`，去除冗余 `outputSchema` 与重复 `structuredContent`，成功仅返回 3 字段紧凑 JSON。
- **服务端强制费用保护** — 基于标准库 SQLite 的每日张数/金额上限、单次费用上限、最大分辨率与并发控制，在调用付费 API *之前*执行拦截。

> **重要说明**：ImageRelay 优化的是 **AI Agent 的上下文 Token 开销**，并**不**代表 Gemini 生图 API 账单同比例下降。实际节省效果取决于你的 Harness、模型 Tokenizer、缓存与工具懒加载策略。

## 核心特性

- **单一语义明确工具（`generate_image`）**：同时支持文生图与参考图编辑/风格一致性（`reference_image_paths`）。
- **双传输协议**：默认 `stdio`（严格 `stderr` 日志），可选 `streamable-http`（默认仅监听 `127.0.0.1`，非回环监听强制要求目录白名单与 Bearer 鉴权）。
- **可靠的文件系统安全**：支持 `IMAGERELAY_ALLOWED_DIRS` 路径边界与符号链接解析、默认禁止意外覆盖（`overwrite=false`）、读取参考图前检查体积、魔数校验真实图片格式。
- **内置实时查价与默认回退**：在 MCP 服务端内部查询公开的 LiteLLM 模型定价索引（本地缓存 24 小时，**不占用**任何 Agent 额外额度）；查询失败、离线或模型未收录时自动回退至内置默认单价（`1K` ≈ `$0.0336`、`2K` ≈ `$0.0504`、`4K` ≈ `$0.1130`）。
- **避免静默重复扣费**：显式关闭 `google-genai` 自动重试（`attempts=1`）；超时 / 5xx 等计费状态不确定的调用标记为 `uncertain` 并保守计入本地每日预算。
- **真实用量观测**：提取 API 返回的 `usage_metadata`（缺失字段标为 `null`，不编造数据），结构化记录到 `stderr` 与可选 JSONL 文件（`IMAGERELAY_STATS_LOG`）。

## 架构说明

```text
AI Agent Harness  ──(MCP: stdio / Streamable HTTP)──▶  ImageRelay  ──(v1beta, retries=1)──▶  Gemini Image API
       ▲                                                    │
       └────── 紧凑 JSON {path, size, estimated_usd} ───────┴──(原子写入 + fsync)──▶  本地图片文件
```

- **品牌与协议分离**：`ImageRelay` 是项目品牌，MCP 是支持的通信协议。当前底层采用 Google Gemini 图像 API（默认 `gemini-nano-banana-3`，可通过 `GEMINI_IMAGE_MODEL` 覆盖），为未来扩展保留空间。
- **本地与远程模式区分**：`streamable-http` 远程模式下，返回的 `path` 属于**服务端文件系统**，不能假设远程客户端可直接读取。

## Token Benchmark

通过真实交互式 MCP `stdio` 握手（`initialize` + `tools/list`）获取协议元数据，使用 `tiktoken==0.14.0`（`o200k_base`、`cl100k_base`）与紧凑 JSON 序列化（`ensure_ascii=False, separators=(',', ':')`）离线测量，**未假设缓存或工具懒加载**。

### 优化前（`gemini-image-mcp v0.1.0`） vs 优化后（`ImageRelay v0.2.0`） — `o200k_base`

| 测量项 | 原始基线 (v0.1.0) | ImageRelay (v0.2.0) | 节省 Token | 降低比例 |
| --- | ---: | ---: | ---: | ---: |
| Server Instructions | 436 | 113 | +323 | +74.1% |
| Tool Description | 573 | 151 | +422 | +73.6% |
| 完整 Tool JSON Schema（`outputSchema`: `True` → `False`） | 738 | 271 | +467 | +63.3% |
| 模拟成功返回结果 | 103 | 24 | +79 | +76.7% |
| 模拟失败返回结果 | 55 | 21 | +34 | +61.8% |
| 单次调用参数 | 38 | 38 | +0 | +0.0% |
| 可选 Agent Rules（EN） | 518 | 194 | +324 | +62.5% |
| 可选 Agent Rules（ZH） | 582 | 247 | +335 | +57.6% |
| **小计（MCP 元数据 + 1 次调用 + 成功返回）** | **1,315** | **446** | **+869** | **+66.1%** |
| **总计（含可选英文 Rules）** | **1,833** | **640** | **+1,193** | **+65.1%** |

> 在 `cl100k_base` 下，小计从 **1,584 → 442（-72.1%）**，含可选英文 Rules 从 **2,098 → 636（-69.7%）**。完整数据及 Skill + CLI 对照见 [benchmarks/report.md](./benchmarks/report.md) 与 [benchmarks/report.json](./benchmarks/report.json)。

**测试局限性**：`tiktoken` 属于可复现的开源近似 Tokenizer，**不能**等同于 Claude / Gemini 等闭源模型的真实 Token 计数；真实 Harness 开销受系统提示词包装、缓存与工具懒加载影响。

## 快速开始

环境要求：Python `>=3.11`、[`uv`](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/Tommie-P-xl/ImageRelay.git
cd ImageRelay
uv sync

# 可选：本地独立调试
cp .env.example .env
# 编辑 .env 填入 GEMINI_API_KEY
```

启动方式：

```bash
# 默认 stdio 模式
uv run imagerelay

# Streamable HTTP 模式（默认仅监听回环地址 http://127.0.0.1:8765/mcp）
uv run imagerelay --transport streamable-http --port 8765

# 非回环地址 HTTP 模式（必须配置允许目录与 Bearer Token）
IMAGERELAY_ALLOWED_DIRS=/srv/images IMAGERELAY_HTTP_TOKEN=YOUR_TOKEN \
  uv run imagerelay --transport streamable-http --host 0.0.0.0 --port 8765
```

## AI Agent 自动安装提示词

将下面这段话直接发给你的 AI 编程助手即可完成自动安装：

```text
请帮我安装并配置 ImageRelay（https://github.com/Tommie-P-xl/ImageRelay）：
1. 检查本地 git、uv 和 Python >=3.11 是否就绪。
2. 克隆仓库到长期目录并执行 `uv sync`。
3. 运行 `uv run pytest -v`（纯离线 Mock，零费用）确认全部通过。
4. 在我的 MCP 客户端配置中添加 `imagerelay`，命令为 `uv --directory <绝对路径> run imagerelay`，GEMINI_API_KEY 写入 `YOUR_GEMINI_API_KEY` 占位符（严禁硬编码或提交真实密钥）。
5. 可选询问我是否将 AGENT_RULES.md 加入规则文件，最后告诉我配置文件路径并提醒我填入 Key 后重载客户端。
```

## 客户端配置

将 `/path/to/ImageRelay` 替换为克隆目录的真实绝对路径，`YOUR_GEMINI_API_KEY` 替换为真实 Key。Windows JSON 中请注意双反斜杠转义（例如 `C:\\path\\to\\ImageRelay`）。

### 通用 `stdio` 配置（Claude Desktop、Cursor、Antigravity、Windsurf、Cline 等）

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

| 客户端 | 常见配置位置 / 命令 |
| --- | --- |
| **Claude Desktop** | `claude_desktop_config.json`（使用上方 `mcpServers` 配置） |
| **Claude Code** | `claude mcp add imagerelay -e GEMINI_API_KEY=YOUR_GEMINI_API_KEY -- uv --directory /path/to/ImageRelay run imagerelay` |
| **Codex** | `codex mcp add imagerelay --env GEMINI_API_KEY=YOUR_GEMINI_API_KEY -- uv --directory /path/to/ImageRelay run imagerelay`（或在 `~/.codex/config.toml` 配置 `[mcp_servers.imagerelay]`） |
| **Cursor** | `.cursor/mcp.json` 或全局 Cursor MCP 设置 |
| **Antigravity** | `~/.gemini/config/mcp_config.json` |
| **Windsurf** | Windsurf MCP 配置（`mcp_config.json`） |
| **Cline** | Cline MCP 设置（`cline_mcp_settings.json`） |
| **通用 Streamable HTTP** | `{"mcpServers":{"imagerelay":{"url":"http://127.0.0.1:8765/mcp"}}}`（启用鉴权时附带 `Authorization: Bearer <TOKEN>`） |

### 从 `gemini-image-mcp` 迁移

- 旧 GitHub 地址 `Tommie-P-xl/gemini-image-mcp` 会自动重定向至 `Tommie-P-xl/ImageRelay`。
- 本地更新 remote：`git remote set-url origin https://github.com/Tommie-P-xl/ImageRelay.git`。
- 旧版 `python server.py` 与已弃用的 `gemini-image-mcp` CLI 别名仍保留兼容（会在 `stderr` 打印迁移提醒）；建议迁移至 `uv run imagerelay` 与配置键名 `imagerelay`。
- 新增环境变量统一使用 `IMAGERELAY_*` 前缀；`GEMINI_API_KEY`、`GEMINI_IMAGE_MODEL`、`GEMINI_IMAGE_TIMEOUT_SECONDS` 保持不变。

## 工具参数：`generate_image`

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `prompt` | `str` | 是 | — | 精炼的画面描述词（推荐英文） |
| `output_path` | `str` | 是 | — | 保存路径（自动递归创建父目录） |
| `aspect_ratio` | `str` | 否 | `"16:9"` | `1:1`、`16:9`、`9:16`、`4:3`、`3:4`、`3:2`、`2:3` |
| `image_size` | `str` | 否 | `"1K"` | `1K`、`2K` 或 `4K`（自动转大写） |
| `reference_image_paths` | `list[str] \| None` | 否 | `None` | 本地参考图路径列表（编辑 / 风格参考） |
| `overwrite` | `bool` | 否 | `false` | 是否允许覆盖已存在的文件 |

**默认紧凑返回结果：**

```json
{"path":"/project/assets/desk.png","size":"1K","estimated_usd":0.0336}
```

设置 `IMAGERELAY_VERBOSE_RESPONSE=true` 可额外返回 `model`、`aspect_ratio`、`mime_type`、`bytes`、`latency_ms`、`usage` 与 `pricing_basis`。

## 费用保护与安全机制

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(必填)* | Gemini API Key（绝不出现在返回结果、日志或提交中） |
| `GEMINI_IMAGE_MODEL` | `gemini-nano-banana-3` | 当前使用的模型 ID |
| `GEMINI_IMAGE_TIMEOUT_SECONDS` | `180` | 单次请求超时时间（秒） |
| `IMAGERELAY_ALLOWED_DIRS` | *(stdio 未限制)* | 逗号或分号分隔的允许读写根目录（非回环 HTTP 必填） |
| `IMAGERELAY_ALLOW_OVERWRITE` | `false` | 是否全局允许覆盖已有文件 |
| `IMAGERELAY_MAX_REF_IMAGES` / `_IMAGE_MB` / `_TOTAL_MB` | `4` / `10` / `20` | 参考图数量、单张大小与总大小上限 |
| `IMAGERELAY_PRICING_LIVE_LOOKUP` / `_TTL_SECONDS` | `true` / `86400` | 服务端内置实时查价开关与本地缓存 TTL（秒）；查不到自动用默认值，零 Agent 额度开销 |
| `IMAGERELAY_PRICING_URL` / `_CACHE` | LiteLLM JSON / `~/.imagerelay/pricing_cache.json` | 自定义定价索引 URL 或本地缓存文件路径 |
| `IMAGERELAY_MAX_RESOLUTION` | `4K` | 服务端最大允许分辨率（`1K`、`2K`、`4K`） |
| `IMAGERELAY_MAX_COST_PER_REQUEST_USD` | `0.25` | 单次请求最大预估费用上限（`0` 表示禁用） |
| `IMAGERELAY_DAILY_MAX_IMAGES` / `_USD` | `50` / `2.00` | UTC 自然日内本地预估张数 / 金额上限（`0` 表示禁用） |
| `IMAGERELAY_MAX_CONCURRENT` | `2` | 最大并发请求数（`0` 表示禁用） |
| `IMAGERELAY_BUDGET_DB` | `~/.imagerelay/budget.sqlite3` | 本地 SQLite WAL 账本路径 |
| `IMAGERELAY_STATS_LOG` | *(未启用)* | 可选 JSONL 统计日志路径 |
| `IMAGERELAY_HTTP_TOKEN` | *(未启用)* | 非回环 HTTP 监听所需的 Bearer 鉴权 Token |

> **注意**：本地预算账本统计的是*预估*输出费用，**不能**替代 Google AI Studio / Cloud 账单的官方 Spend Cap。可选的 Harness 层路由模板见 [AGENT_RULES.md](./AGENT_RULES.md) 与 [AGENT_RULES.en.md](./AGENT_RULES.en.md)。

## 测试与开发

```bash
# 运行离线单元、安全、预算、并发与 stdio 协议测试
uv run pytest -v

# 复现基于 v0.1.0 基线的 Token Benchmark
uv run python benchmarks/token_benchmark.py
```

GitHub Actions 默认在 `ubuntu-latest` 与 `windows-latest` 双平台运行全套离线测试，不消耗任何真实 API 额度。

## 开源协议

基于 [MIT License](./LICENSE) 开源。
