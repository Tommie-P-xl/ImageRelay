# ImageRelay Token Benchmark Report

- **Baseline**: `gemini-image-mcp v0.1.0 (baseline)` (git `121ca6d`)
- **Current**: `ImageRelay v0.2.0 (refactored)` (git `81d6bc4`)
- **Tokenizer**: `tiktoken==0.14.0` (`o200k_base`, `cl100k_base`)
- **Serialization**: `json.dumps(obj, ensure_ascii=False, separators=(',', ':'))`
- **Tool Count**: 1 → 1 (`outputSchema`: True → False)
- **Caching / Lazy Loading Assumed**: No

## Before vs After (`o200k_base`)

| Component | Baseline (v0.1.0) | ImageRelay (v0.2.0) | Saved | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Server Instructions | 436 | 113 | +323 | +74.1% |
| Tool Description | 573 | 151 | +422 | +73.6% |
| Full Tool JSON Schema | 738 | 271 | +467 | +63.3% |
| Simulated Success Result | 103 | 24 | +79 | +76.7% |
| Simulated Error Result | 55 | 21 | +34 | +61.8% |
| Single Call Arguments | 38 | 38 | +0 | +0.0% |
| Agent Rules (EN, optional) | 518 | 194 | +324 | +62.5% |
| Agent Rules (ZH, optional) | 582 | 247 | +335 | +57.6% |
| **Subtotal: MCP Metadata + 1 Call + Success** | 1315 | 446 | +869 | +66.1% |
| **Total incl. Optional EN Rules** | 1833 | 640 | +1193 | +65.1% |

## Before vs After (`cl100k_base`)

| Component | Baseline (v0.1.0) | ImageRelay (v0.2.0) | Saved | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Server Instructions | 547 | 118 | +429 | +78.4% |
| Tool Description | 724 | 151 | +573 | +79.1% |
| Full Tool JSON Schema | 876 | 263 | +613 | +70.0% |
| Simulated Success Result | 123 | 23 | +100 | +81.3% |
| Simulated Error Result | 66 | 22 | +44 | +66.7% |
| Single Call Arguments | 38 | 38 | +0 | +0.0% |
| Agent Rules (EN, optional) | 514 | 194 | +320 | +62.3% |
| Agent Rules (ZH, optional) | 707 | 304 | +403 | +57.0% |
| **Subtotal: MCP Metadata + 1 Call + Success** | 1584 | 442 | +1142 | +72.1% |
| **Total incl. Optional EN Rules** | 2098 | 636 | +1462 | +69.7% |

## Reference Comparison: ImageRelay MCP vs Equivalent Skill + CLI

> Illustrative apples-to-apples estimate for identical capability and result payload (1 call, no caching).

| Approach | `o200k_base` | `cl100k_base` | Notes |
| --- | ---: | ---: | --- |
| ImageRelay MCP (instructions + schema + call + result) | 446 | 442 | Structured tool call, works across MCP clients |
| Equivalent Skill + CLI snippet (spec + bash call + result) | 183 | 180 | Lower definition tokens, requires shell tool |

## Limitations

- Counts are measured with tiktoken (o200k_base, cl100k_base) as reproducible approximations.
- Actual token counts vary across Claude, Gemini, and other proprietary tokenizers.
- Actual Harness overhead depends on system prompt wrapping, caching, and lazy tool loading.
- Savings apply to AI Agent context tokens only, NOT Gemini image generation API billing.
