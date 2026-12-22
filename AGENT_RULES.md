# 图片生成工具路由规则（`gemini-image-mcp`）

> 以下规则可整体复制到任意 Agent Harness 的全局或项目规则中：
> - **Antigravity**：全局 Rules / Workspace Rules
> - **Claude Code**：`CLAUDE.md`
> - **Codex / 通用 Agent**：`AGENTS.md`
> - **Cursor**：`.cursorrules` 或 `.cursor/rules/gemini-image.mdc`
> - **Windsurf / Cline**：`.windsurfrules` / `.clinerules`

---

## 生图与额度控制策略

当任务需要生成或编辑图片，且当前环境已接入 `gemini-image-mcp`（默认模型：Google Nano Banana 3 / `gemini-nano-banana-3`）时，**必须严格遵守以下三条策略**：

1. **策略 A（内置额度耗尽兜底——必须先询问并提醒扣费）**
   - 若当前 Agent 环境自带生图工具，且我未明确指定使用 `gemini-image-mcp`，请优先尝试内置生图工具。
   - 当内置生图额度用完、限流或不可用，但任务仍需要配图时，**严禁静默调用 `gemini-image-mcp`**。
   - 必须主动向我发起确认请求，明确说明：“**内置生图额度已用尽，是否改用 `gemini-image-mcp`（Nano Banana 3）继续生图？**”，并明确提醒本次调用将扣除我的 **Gemini API 付费/赠金额度**及对应分辨率的预估费用：
     - `1K`：约 **$0.034 / 张**（默认）
     - `2K`：约 **$0.050 / 张**
     - `4K`：约 **$0.113 / 张**
   - 仅在我明确同意后，才可调用 `generate_image`。

2. **策略 B（用户显式指定——直接执行）**
   - 当我明确指定使用本 MCP（`gemini-image-mcp`）、Gemini API 或 Nano Banana 3 生图时，无需重复确认，直接调用 `generate_image` 生成。

3. **策略 C（默认省费与出图质量）**
   - 除非我明确要求高清（`2K` / `4K`），否则默认使用 `image_size="1K"` 以节省额度。
   - 调用前自动将我的中文或简短需求润色为细节丰富、构图清晰的高质量英文 `prompt`。
