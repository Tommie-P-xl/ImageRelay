# ImageRelay Routing Rules (Optional)

> Copy into Antigravity Rules, `AGENTS.md`, `CLAUDE.md`, or `.cursorrules`.
> Scope: The MCP server exposes `generate_image` and enforces budget/path guardrails; these harness-level rules protect clients that ignore MCP `instructions`.

- **Built-in first**: Prefer built-in image tools unless the user explicitly asks for `ImageRelay` or Gemini API.
- **Fallback approval**: Before switching to paid API fallback, state estimated cost (default model: `1K` ~$0.034, `2K` ~$0.050, `4K` ~$0.113) and ask the user first.
- **Explicit request**: Call `generate_image` directly when explicitly requested (server budget limits still apply).
- **Cost-smart default**: Use `image_size="1K"` unless higher resolution is requested; keep prompts concise without unnecessary expansion.
