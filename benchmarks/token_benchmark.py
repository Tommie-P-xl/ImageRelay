"""Reproducible offline Token Benchmark for ImageRelay (vs v0.1.0 baseline).

Measures MCP protocol metadata obtained via a real interactive ``stdio``
subprocess (``initialize`` + ``tools/list``) rather than scanning source text,
plus simulated tool call arguments, success/error payloads, and optional agent
rule templates. Runs 100% offline with zero Gemini API calls.

Note on tokenizers:
    Uses ``tiktoken`` (``o200k_base`` and ``cl100k_base``) as reproducible,
    openly available reference tokenizers. Do NOT treat these counts as exact
    token counts for Claude, Gemini, or other proprietary tokenizers.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import tiktoken

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENCODINGS = ("o200k_base", "cl100k_base")
SERIALIZATION_FORMAT = "json.dumps(obj, ensure_ascii=False, separators=(',', ':'))"

SAMPLE_CALL_ARGS = {
    "prompt": "Minimalist isometric studio desk with soft daylight and warm oak finish",
    "output_path": "assets/desk.png",
    "aspect_ratio": "16:9",
    "image_size": "1K",
}

# Simulated baseline v0.1.0 outputs (mirrors original server.py output format exactly).
BASELINE_SUCCESS_TEXT = "\n".join(
    [
        "图片生成成功（已直接写入本地文件，未返回 Base64 以保护上下文）。",
        "- 保存路径：/project/assets/desk.png",
        "- 调用模型：gemini-nano-banana-3",
        "- 分辨率 / 画幅：1K / 16:9",
        "- MIME 类型：image/jpeg",
        "- 文件大小：483.1 KB",
        "- 预估费用：$0.034 USD（参考单价，以 Google 账单为准）",
    ]
)
BASELINE_ERROR_TEXT = (
    "Gemini API 额度不足、触发限流或触及消费上限（Spend Cap）（HTTP 429）。"
    "请前往 Google AI Studio 检查配额、账单状态及 Spend Cap 设置。"
    "详情：RESOURCE_EXHAUSTED: quota exceeded"
)

# Simulated refactored ImageRelay v0.2.0 outputs (matches imagerelay/server.py).
NEW_SUCCESS_TEXT = json.dumps(
    {"path": "/project/assets/desk.png", "size": "1K", "estimated_usd": 0.0336},
    ensure_ascii=False,
    separators=(",", ":"),
)
NEW_ERROR_TEXT = (
    "Quota/rate limit or Spend Cap hit (HTTP 429). Check Google AI Studio billing and limits."
)

# Fair apples-to-apples reference comparison: Skill markdown + CLI invocation snippet.
SKILL_CLI_SPEC_TEXT = (
    "Skill: generate-image\n"
    "Use when generating or editing images via Gemini API and saving to local disk.\n"
    "Command: imagerelay-cli --prompt <en_prompt> --out <path> --ratio <16:9|1:1|...> "
    "--size <1K|2K|4K> [--ref <path> ...] [--overwrite]\n"
    "Default 1K. Warn user of estimated cost ($0.0336/$0.0504/$0.1130) before paid fallback. "
    "Output JSON: {path,size,estimated_usd}."
)
SKILL_CLI_CALL_TEXT = (
    'bash: imagerelay-cli --prompt "'
    + SAMPLE_CALL_ARGS["prompt"]
    + '" --out "assets/desk.png" --ratio "16:9" --size "1K"'
)


def _compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _count_tokens(text: str, encoders: dict[str, tiktoken.Encoding]) -> dict[str, int]:
    return {name: len(enc.encode(text)) for name, enc in encoders.items()}


def _git_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except Exception:
        return "unknown"


def _probe_stdio_metadata(server_script: Path) -> tuple[str, list[dict[str, Any]]]:
    """Run an interactive MCP stdio handshake and return (instructions, tools_list)."""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("GEMINI_API_KEY", None)

    proc = subprocess.Popen(
        [sys.executable, str(server_script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
    )
    timed_out = threading.Event()
    watchdog = threading.Timer(
        20.0, lambda: (timed_out.set(), proc.kill() if proc.poll() is None else None)
    )
    watchdog.start()

    try:
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        def _send(obj: dict[str, Any]) -> None:
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        def _recv_json() -> dict[str, Any]:
            while True:
                line = proc.stdout.readline()
                if not line:
                    err = proc.stderr.read()
                    raise RuntimeError(f"Unexpected EOF from server.py; stderr={err}")
                stripped = line.strip()
                if stripped:
                    return json.loads(stripped)

        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "imagerelay-benchmark", "version": "1.0.0"},
                },
            }
        )
        init_resp = _recv_json()
        if init_resp.get("id") != 1:
            raise RuntimeError(f"Unexpected init response: {init_resp}")

        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = _recv_json()
        if tools_resp.get("id") != 2:
            raise RuntimeError(f"Unexpected tools/list response: {tools_resp}")

        proc.stdin.close()
        proc.wait(timeout=10)
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    if timed_out.is_set():
        raise RuntimeError("Benchmark stdio handshake timed out")

    instructions = init_resp["result"].get("instructions") or ""
    tools = tools_resp["result"].get("tools") or []
    return instructions, tools


def _measure_snapshot(*, label: str, success_text: str, error_text: str) -> dict[str, Any]:
    encoders = {name: tiktoken.get_encoding(name) for name in ENCODINGS}
    instructions, tools = _probe_stdio_metadata(PROJECT_ROOT / "server.py")
    tool = next(t for t in tools if t.get("name") == "generate_image")
    description = tool.get("description") or ""
    full_tool_json = _compact_json(tool)
    call_args_json = _compact_json(SAMPLE_CALL_ARGS)

    rules_zh_path = PROJECT_ROOT / "AGENT_RULES.md"
    rules_en_path = PROJECT_ROOT / "AGENT_RULES.en.md"
    rules_zh = rules_zh_path.read_text(encoding="utf-8") if rules_zh_path.is_file() else ""
    rules_en = rules_en_path.read_text(encoding="utf-8") if rules_en_path.is_file() else ""

    items = {
        "server_instructions": _count_tokens(instructions, encoders),
        "tool_description": _count_tokens(description, encoders),
        "full_tool_schema": _count_tokens(full_tool_json, encoders),
        "success_result": _count_tokens(success_text, encoders),
        "error_result": _count_tokens(error_text, encoders),
        "single_call_args": _count_tokens(call_args_json, encoders),
        "agent_rules_zh": _count_tokens(rules_zh, encoders),
        "agent_rules_en": _count_tokens(rules_en, encoders),
    }

    # Totals reflecting typical Harness context injection (excluding optional rules separately).
    items["total_mcp_metadata_plus_success"] = {
        enc: (
            items["server_instructions"][enc]
            + items["full_tool_schema"][enc]
            + items["single_call_args"][enc]
            + items["success_result"][enc]
        )
        for enc in ENCODINGS
    }
    items["total_with_rules_en"] = {
        enc: items["total_mcp_metadata_plus_success"][enc] + items["agent_rules_en"][enc]
        for enc in ENCODINGS
    }

    return {
        "label": label,
        "git_sha": _git_sha(),
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "tokenizer_library": f"tiktoken=={tiktoken.__version__}",
        "encodings": list(ENCODINGS),
        "serialization": SERIALIZATION_FORMAT,
        "tool_count": len(tools),
        "tool_names": [t.get("name") for t in tools],
        "has_output_schema": tool.get("outputSchema") is not None,
        "includes_server_instructions_in_total": True,
        "includes_agent_rules_in_base_total": False,
        "lazy_loading_or_prompt_caching_assumed": False,
        "metrics": items,
        "sample_payloads": {
            "success_result": success_text,
            "error_result": error_text,
            "single_call_args": call_args_json,
        },
        "limitations": [
            "Counts are measured with tiktoken (o200k_base, cl100k_base) as reproducible approximations.",
            "Actual token counts vary across Claude, Gemini, and other proprietary tokenizers.",
            "Actual Harness overhead depends on system prompt wrapping, caching, and lazy tool loading.",
            "Savings apply to AI Agent context tokens only, NOT Gemini image generation API billing.",
        ],
    }


def _pct_change(before: int, after: int) -> float:
    if before == 0:
        return 0.0
    return round(((before - after) / before) * 100.0, 1)


def _render_markdown(baseline: dict[str, Any], current: dict[str, Any], skill_ref: dict[str, Any]) -> str:
    rows_def = [
        ("Server Instructions", "server_instructions"),
        ("Tool Description", "tool_description"),
        ("Full Tool JSON Schema", "full_tool_schema"),
        ("Simulated Success Result", "success_result"),
        ("Simulated Error Result", "error_result"),
        ("Single Call Arguments", "single_call_args"),
        ("Agent Rules (EN, optional)", "agent_rules_en"),
        ("Agent Rules (ZH, optional)", "agent_rules_zh"),
        ("**Subtotal: MCP Metadata + 1 Call + Success**", "total_mcp_metadata_plus_success"),
        ("**Total incl. Optional EN Rules**", "total_with_rules_en"),
    ]

    lines = [
        "# ImageRelay Token Benchmark Report",
        "",
        f"- **Baseline**: `{baseline['label']}` (git `{baseline['git_sha']}`)",
        f"- **Current**: `{current['label']}` (git `{current['git_sha']}`)",
        f"- **Tokenizer**: `{current['tokenizer_library']}` (`o200k_base`, `cl100k_base`)",
        f"- **Serialization**: `{SERIALIZATION_FORMAT}`",
        f"- **Tool Count**: {baseline['tool_count']} → {current['tool_count']} (`outputSchema`: {baseline.get('has_output_schema')} → {current.get('has_output_schema')})",
        f"- **Caching / Lazy Loading Assumed**: No",
        "",
        "## Before vs After (`o200k_base`)",
        "",
        "| Component | Baseline (v0.1.0) | ImageRelay (v0.2.0) | Saved | Reduction |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for title, key in rows_def:
        b = baseline["metrics"][key]["o200k_base"]
        c = current["metrics"][key]["o200k_base"]
        diff = b - c
        pct = _pct_change(b, c)
        lines.append(f"| {title} | {b} | {c} | {diff:+d} | {pct:+.1f}% |")

    lines.extend(
        [
            "",
            "## Before vs After (`cl100k_base`)",
            "",
            "| Component | Baseline (v0.1.0) | ImageRelay (v0.2.0) | Saved | Reduction |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for title, key in rows_def:
        b = baseline["metrics"][key]["cl100k_base"]
        c = current["metrics"][key]["cl100k_base"]
        diff = b - c
        pct = _pct_change(b, c)
        lines.append(f"| {title} | {b} | {c} | {diff:+d} | {pct:+.1f}% |")

    lines.extend(
        [
            "",
            "## Reference Comparison: ImageRelay MCP vs Equivalent Skill + CLI",
            "",
            "> Illustrative apples-to-apples estimate for identical capability and result payload (1 call, no caching).",
            "",
            "| Approach | `o200k_base` | `cl100k_base` | Notes |",
            "| --- | ---: | ---: | --- |",
            f"| ImageRelay MCP (instructions + schema + call + result) | {current['metrics']['total_mcp_metadata_plus_success']['o200k_base']} | {current['metrics']['total_mcp_metadata_plus_success']['cl100k_base']} | Structured tool call, works across MCP clients |",
            f"| Equivalent Skill + CLI snippet (spec + bash call + result) | {skill_ref['total']['o200k_base']} | {skill_ref['total']['cl100k_base']} | Lower definition tokens, requires shell tool |",
            "",
            "## Limitations",
            "",
        ]
    )
    for note in current["limitations"]:
        lines.append(f"- {note}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Reproducible offline Token Benchmark for ImageRelay.")
    parser.add_argument(
        "--capture-baseline",
        type=Path,
        default=None,
        help="Capture pre-refactor baseline snapshot to the given JSON path and exit.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=PROJECT_ROOT / "benchmarks" / "baseline_v0_1_0.json",
        help="Path to baseline JSON file for comparison.",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=PROJECT_ROOT / "benchmarks" / "report.json",
        help="Output JSON report path.",
    )
    parser.add_argument(
        "--out-md",
        type=Path,
        default=PROJECT_ROOT / "benchmarks" / "report.md",
        help="Output Markdown report path.",
    )
    args = parser.parse_args(argv)

    if args.capture_baseline is not None:
        snapshot = _measure_snapshot(
            label="gemini-image-mcp v0.1.0 (baseline)",
            success_text=BASELINE_SUCCESS_TEXT,
            error_text=BASELINE_ERROR_TEXT,
        )
        args.capture_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.capture_baseline.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"Captured baseline to {args.capture_baseline}")
        return

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    current = _measure_snapshot(
        label="ImageRelay v0.2.0 (refactored)",
        success_text=NEW_SUCCESS_TEXT,
        error_text=NEW_ERROR_TEXT,
    )

    encoders = {name: tiktoken.get_encoding(name) for name in ENCODINGS}
    skill_spec = _count_tokens(SKILL_CLI_SPEC_TEXT, encoders)
    skill_call = _count_tokens(SKILL_CLI_CALL_TEXT, encoders)
    skill_res = current["metrics"]["success_result"]
    skill_ref = {
        "spec": skill_spec,
        "call": skill_call,
        "result": skill_res,
        "total": {enc: skill_spec[enc] + skill_call[enc] + skill_res[enc] for enc in ENCODINGS},
    }

    report = {
        "baseline": baseline,
        "current": current,
        "skill_cli_reference": skill_ref,
        "comparison": {
            key: {
                enc: {
                    "before": baseline["metrics"][key][enc],
                    "after": current["metrics"][key][enc],
                    "saved": baseline["metrics"][key][enc] - current["metrics"][key][enc],
                    "reduction_pct": _pct_change(
                        baseline["metrics"][key][enc], current["metrics"][key][enc]
                    ),
                }
                for enc in ENCODINGS
            }
            for key in current["metrics"]
        },
    }

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md = _render_markdown(baseline, current, skill_ref)
    args.out_md.write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
