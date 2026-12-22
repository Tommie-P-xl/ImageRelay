# Image Generation Routing Rules (`gemini-image-mcp`)

> Copy these rules into your global or project rule file for any Agent Harness:
> - **Antigravity**: Global Rules / Workspace Rules
> - **Claude Code**: `CLAUDE.md`
> - **Codex / Generic Agent**: `AGENTS.md`
> - **Cursor**: `.cursorrules` or `.cursor/rules/gemini-image.mdc`
> - **Windsurf / Cline**: `.windsurfrules` / `.clinerules`

---

## Image Generation & Cost Control Policy

When a task requires generating or editing images and `gemini-image-mcp` (default model: Google Nano Banana 3 / `gemini-nano-banana-3`) is connected, **strictly follow these three policies**:

1. **Policy A (Built-in Quota Fallback — Always Ask & Warn About Cost First)**
   - If the current Agent Harness provides a built-in image generation tool and the user did not explicitly request `gemini-image-mcp`, try the built-in tool first.
   - When the built-in quota is exhausted, rate-limited, or unavailable and the task still needs images, **NEVER invoke `gemini-image-mcp` silently**.
   - Proactively ask the user for confirmation: *"Built-in image generation quota is exhausted. Would you like to continue with `gemini-image-mcp` (Nano Banana 3)?"* and explicitly warn that this consumes the user's **Gemini API paid/credit quota** with the estimated cost per image:
     - `1K`: **~$0.034 / image** (default)
     - `2K`: **~$0.050 / image**
     - `4K`: **~$0.113 / image**
   - Call `generate_image` only after the user explicitly agrees.

2. **Policy B (Explicit User Request — Execute Directly)**
   - When the user explicitly asks to use `gemini-image-mcp`, the Gemini API, or Nano Banana 3, invoke `generate_image` directly without redundant confirmation.

3. **Policy C (Default Cost Saving & Prompt Quality)**
   - Unless the user explicitly requests high resolution (`2K` / `4K`), default to `image_size="1K"` to save quota.
   - Before calling the tool, automatically refine brief or non-English requests into a detailed, well-composed English `prompt`.
