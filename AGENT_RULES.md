# ImageRelay 路由规则模板（可选）

> 可复制到 Antigravity Rules、`AGENTS.md`、`CLAUDE.md`、`.cursorrules` 等文件。
> 说明：MCP Server 仅暴露工具能力并强制执行服务端预算/路径限制；以下为 Harness 层路由约定（适配不读取 Server Instructions 的客户端）。

- **优先内置**：用户未指定 `ImageRelay` 或 Gemini API 时，优先使用环境自带的生图工具。
- **兜底确认**：内置不可用且需改用付费 API 时，先说明预估费用（默认模型 `1K`≈\$0.034、`2K`≈\$0.050、`4K`≈\$0.113）并征得用户同意后再调用。
- **显式直连**：用户明确指定 `ImageRelay` / Gemini API 时直接执行（仍受服务端预算约束）。
- **省费默认**：默认 `image_size="1K"`，按需精炼英文 `prompt`，避免无意义扩写。
