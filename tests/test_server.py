"""Comprehensive Mock unit and stdio handshake tests for gemini-image-mcp.

All tests run completely offline without consuming any real Gemini API quota.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from google.genai import errors as genai_errors
from google.genai import types
from mcp.server.mcpserver.exceptions import ToolError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import server  # noqa: E402

# Minimal valid 1x1 PNG bytes.
FAKE_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
FAKE_PNG_B64 = base64.b64encode(FAKE_PNG_BYTES).decode("ascii")


def _make_success_response(
    data: bytes = FAKE_PNG_BYTES,
    mime_type: str = "image/png",
) -> SimpleNamespace:
    part = SimpleNamespace(
        inline_data=SimpleNamespace(data=data, mime_type=mime_type),
        text=None,
    )
    candidate = SimpleNamespace(
        content=SimpleNamespace(parts=[part]),
        finish_reason="STOP",
        finish_message=None,
    )
    return SimpleNamespace(
        prompt_feedback=None,
        candidates=[candidate],
    )


def _mock_client(response: Any = None, side_effect: Exception | None = None) -> MagicMock:
    client = MagicMock()
    if side_effect is not None:
        client.models.generate_content.side_effect = side_effect
    else:
        client.models.generate_content.return_value = (
            response if response is not None else _make_success_response()
        )
    return client


@pytest.fixture
def fake_api_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = "test-fake-gemini-key-12345"
    monkeypatch.setenv("GEMINI_API_KEY", key)
    monkeypatch.delenv("GEMINI_IMAGE_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_IMAGE_TIMEOUT_SECONDS", raising=False)
    return key


class TestSchemaAndInstructions:
    def test_server_instructions_contain_routing_and_pricing_policies(self) -> None:
        instructions = server.mcp.instructions or ""
        assert "策略 A" in instructions
        assert "内置生图额度已用尽" in instructions
        assert "gemini-image-mcp" in instructions
        assert "Nano Banana 3" in instructions
        assert "$0.034" in instructions
        assert "$0.050" in instructions
        assert "$0.113" in instructions
        assert "策略 B" in instructions
        assert "策略 C" in instructions
        assert 'image_size="1K"' in instructions

    async def test_list_tools_exposes_generate_image_schema(self) -> None:
        tools = await server.mcp.list_tools()
        tool_map = {t.name: t for t in tools}
        assert "generate_image" in tool_map

        tool = tool_map["generate_image"]
        description = tool.description or ""
        assert "策略 A" in description
        assert "策略 B" in description
        assert "策略 C" in description
        assert "$0.034" in description
        assert "$0.050" in description
        assert "$0.113" in description

        schema = tool.input_schema
        props = schema["properties"]
        for field in (
            "prompt",
            "output_path",
            "aspect_ratio",
            "image_size",
            "reference_image_paths",
        ):
            assert field in props

        assert set(schema.get("required", [])) == {"prompt", "output_path"}
        assert props["aspect_ratio"]["default"] == "16:9"
        assert props["image_size"]["default"] == "1K"


class TestGenerateImageSuccess:
    async def test_saves_image_creates_parent_dirs_and_omits_base64(
        self,
        fake_api_key: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        output_file = tmp_path / "nested" / "deep" / "result.png"
        mock_client = _mock_client()

        with patch.object(server.genai, "Client", return_value=mock_client) as mock_ctor:
            summary = await server.generate_image(
                prompt="A crisp architectural illustration of a sunlit studio.",
                output_path=str(output_file),
            )

        # Verify file written accurately with auto-created parent directories.
        assert output_file.is_file()
        assert output_file.read_bytes() == FAKE_PNG_BYTES

        # Verify Client constructed with v1beta and 180s (180000ms) timeout.
        _, ctor_kwargs = mock_ctor.call_args
        assert ctor_kwargs["api_key"] == fake_api_key
        http_opts = ctor_kwargs["http_options"]
        assert isinstance(http_opts, types.HttpOptions)
        assert http_opts.api_version == "v1beta"
        assert http_opts.timeout == 180_000

        # Verify generate_content payload.
        _, call_kwargs = mock_client.models.generate_content.call_args
        assert call_kwargs["model"] == "gemini-nano-banana-3"
        assert call_kwargs["contents"] == "A crisp architectural illustration of a sunlit studio."
        config = call_kwargs["config"]
        assert config.response_modalities == ["IMAGE"]
        assert config.image_config.aspect_ratio == "16:9"
        assert config.image_config.image_size == "1K"

        # Verify structured text summary and strict no-Base64 guarantee.
        assert str(output_file.resolve()) in summary
        assert "gemini-nano-banana-3" in summary
        assert "1K" in summary
        assert "16:9" in summary
        assert "image/png" in summary
        assert "KB" in summary
        assert "$0.034" in summary
        assert FAKE_PNG_B64 not in summary

        # Verify stdout is completely untouched.
        captured = capsys.readouterr()
        assert captured.out == ""

    @pytest.mark.parametrize(
        ("raw_size", "expected_size", "expected_cost"),
        [
            (" 1k ", "1K", "$0.034"),
            (" 2k ", "2K", "$0.050"),
            ("4k", "4K", "$0.113"),
        ],
    )
    async def test_image_size_normalization_and_cost(
        self,
        fake_api_key: str,
        tmp_path: Path,
        raw_size: str,
        expected_size: str,
        expected_cost: str,
    ) -> None:
        output_file = tmp_path / f"img_{expected_size}.png"
        mock_client = _mock_client()

        with patch.object(server.genai, "Client", return_value=mock_client):
            summary = await server.generate_image(
                prompt="Minimal geometric poster.",
                output_path=str(output_file),
                aspect_ratio=" 1:1 ",
                image_size=raw_size,
            )

        _, call_kwargs = mock_client.models.generate_content.call_args
        assert call_kwargs["config"].image_config.image_size == expected_size
        assert call_kwargs["config"].image_config.aspect_ratio == "1:1"
        assert expected_size in summary
        assert expected_cost in summary

    async def test_model_env_override_and_base64_str_payload(
        self,
        fake_api_key: str,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("GEMINI_IMAGE_MODEL", "gemini-nano-banana-3-preview")
        output_file = tmp_path / "override.png"
        response = _make_success_response(data=FAKE_PNG_B64, mime_type="image/png")  # type: ignore[arg-type]
        mock_client = _mock_client(response=response)

        with patch.object(server.genai, "Client", return_value=mock_client):
            summary = await server.generate_image(
                prompt="Editorial ceramic teacup photo.",
                output_path=str(output_file),
            )

        assert output_file.read_bytes() == FAKE_PNG_BYTES
        _, call_kwargs = mock_client.models.generate_content.call_args
        assert call_kwargs["model"] == "gemini-nano-banana-3-preview"
        assert "gemini-nano-banana-3-preview" in summary

    async def test_reference_images_loaded_as_multimodal_parts(
        self,
        fake_api_key: str,
        tmp_path: Path,
    ) -> None:
        ref_png = tmp_path / "ref1.png"
        ref_jpg = tmp_path / "ref2.jpg"
        ref_png.write_bytes(FAKE_PNG_BYTES)
        ref_jpg.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG")
        output_file = tmp_path / "edited.png"
        mock_client = _mock_client()

        with patch.object(server.genai, "Client", return_value=mock_client):
            summary = await server.generate_image(
                prompt="Keep the character consistent in a rainy neon alley.",
                output_path=str(output_file),
                reference_image_paths=[str(ref_png), str(ref_jpg)],
            )

        _, call_kwargs = mock_client.models.generate_content.call_args
        contents = call_kwargs["contents"]
        assert isinstance(contents, list)
        assert len(contents) == 3
        assert isinstance(contents[0], types.Part)
        assert contents[0].inline_data.mime_type == "image/png"
        assert isinstance(contents[1], types.Part)
        assert contents[1].inline_data.mime_type == "image/jpeg"
        assert contents[2] == "Keep the character consistent in a rainy neon alley."
        assert "参考图数量：2" in summary


class TestValidationAndErrorHandling:
    async def test_missing_api_key_raises_clear_chinese_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with pytest.raises(ToolError, match="GEMINI_API_KEY"):
            await server.generate_image(
                prompt="A sunset over mountains.",
                output_path=str(tmp_path / "out.png"),
            )
        assert capsys.readouterr().out == ""

    async def test_placeholder_api_key_rejected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY")
        with pytest.raises(ToolError, match="GEMINI_API_KEY"):
            await server.generate_image(
                prompt="A sunset over mountains.",
                output_path=str(tmp_path / "out.png"),
            )

    async def test_empty_prompt_rejected(self, fake_api_key: str, tmp_path: Path) -> None:
        with pytest.raises(ToolError, match="prompt"):
            await server.generate_image(prompt="   ", output_path=str(tmp_path / "out.png"))

    async def test_invalid_aspect_ratio_rejected(self, fake_api_key: str, tmp_path: Path) -> None:
        with pytest.raises(ToolError, match="画幅比例"):
            await server.generate_image(
                prompt="Valid prompt",
                output_path=str(tmp_path / "out.png"),
                aspect_ratio="21:9",
            )

    async def test_invalid_image_size_rejected(self, fake_api_key: str, tmp_path: Path) -> None:
        with pytest.raises(ToolError, match="分辨率档位"):
            await server.generate_image(
                prompt="Valid prompt",
                output_path=str(tmp_path / "out.png"),
                image_size="8K",
            )

    async def test_missing_reference_image_rejected(
        self, fake_api_key: str, tmp_path: Path
    ) -> None:
        missing = tmp_path / "does_not_exist.png"
        with pytest.raises(ToolError, match="does_not_exist.png"):
            await server.generate_image(
                prompt="Valid prompt",
                output_path=str(tmp_path / "out.png"),
                reference_image_paths=[str(missing)],
            )

    async def test_safety_filter_via_prompt_feedback(
        self, fake_api_key: str, tmp_path: Path
    ) -> None:
        blocked = SimpleNamespace(
            prompt_feedback=SimpleNamespace(
                block_reason="SAFETY",
                block_reason_message="blocked by policy",
            ),
            candidates=[],
        )
        mock_client = _mock_client(response=blocked)
        with patch.object(server.genai, "Client", return_value=mock_client):
            with pytest.raises(ToolError, match="安全策略拦截"):
                await server.generate_image(
                    prompt="Unsafe prompt",
                    output_path=str(tmp_path / "out.png"),
                )

    async def test_safety_filter_via_finish_reason(
        self, fake_api_key: str, tmp_path: Path
    ) -> None:
        blocked = SimpleNamespace(
            prompt_feedback=None,
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(parts=[]),
                    finish_reason="SAFETY",
                    finish_message="image safety triggered",
                )
            ],
        )
        mock_client = _mock_client(response=blocked)
        with patch.object(server.genai, "Client", return_value=mock_client):
            with pytest.raises(ToolError, match="安全过滤拦截"):
                await server.generate_image(
                    prompt="Unsafe prompt",
                    output_path=str(tmp_path / "out.png"),
                )

    async def test_quota_and_spend_cap_error(
        self, fake_api_key: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        api_err = genai_errors.APIError(
            429,
            {"error": {"code": 429, "message": "RESOURCE_EXHAUSTED: spend cap reached"}},
        )
        mock_client = _mock_client(side_effect=api_err)
        with patch.object(server.genai, "Client", return_value=mock_client):
            with pytest.raises(ToolError, match="Spend Cap"):
                await server.generate_image(
                    prompt="Quota test",
                    output_path=str(tmp_path / "out.png"),
                )
        assert capsys.readouterr().out == ""

    async def test_auth_error_returns_chinese_message(
        self, fake_api_key: str, tmp_path: Path
    ) -> None:
        api_err = genai_errors.APIError(
            403,
            {"error": {"code": 403, "message": "API_KEY_INVALID: key not valid"}},
        )
        mock_client = _mock_client(side_effect=api_err)
        with patch.object(server.genai, "Client", return_value=mock_client):
            with pytest.raises(ToolError, match="鉴权失败"):
                await server.generate_image(
                    prompt="Auth test",
                    output_path=str(tmp_path / "out.png"),
                )

    async def test_timeout_error_returns_chinese_message(
        self, fake_api_key: str, tmp_path: Path
    ) -> None:
        mock_client = _mock_client(side_effect=TimeoutError("timed out"))
        with patch.object(server.genai, "Client", return_value=mock_client):
            with pytest.raises(ToolError, match="超时"):
                await server.generate_image(
                    prompt="Timeout test",
                    output_path=str(tmp_path / "out.png"),
                )


class TestStdioProtocolCleanliness:
    def test_stdio_subprocess_handshake_has_clean_jsonrpc_stdout(self) -> None:
        import threading

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("GEMINI_API_KEY", None)

        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest-client", "version": "0.1.0"},
            },
        }
        initialized_notif = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        list_tools_req = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        }

        proc = subprocess.Popen(
            [sys.executable, str(PROJECT_ROOT / "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )

        timed_out = threading.Event()

        def _kill_on_timeout() -> None:
            timed_out.set()
            if proc.poll() is None:
                proc.kill()

        watchdog = threading.Timer(20.0, _kill_on_timeout)
        watchdog.start()

        stdout_lines: list[str] = []
        stderr_output = ""
        try:
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

            def _read_next_nonempty_line() -> str:
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        return ""
                    stripped = line.strip()
                    if stripped:
                        stdout_lines.append(stripped)
                        return stripped

            # 1. Send initialize and wait for its response before proceeding.
            proc.stdin.write(json.dumps(init_req) + "\n")
            proc.stdin.flush()
            init_line = _read_next_nonempty_line()
            assert init_line, "Did not receive initialize response on stdout"

            # 2. Send initialized notification and tools/list, wait for response.
            proc.stdin.write(json.dumps(initialized_notif) + "\n")
            proc.stdin.write(json.dumps(list_tools_req) + "\n")
            proc.stdin.flush()
            tools_line = _read_next_nonempty_line()
            assert tools_line, "Did not receive tools/list response on stdout"

            # 3. Gracefully close stdin so the stdio server exits cleanly.
            proc.stdin.close()
            for extra in proc.stdout:
                stripped = extra.strip()
                if stripped:
                    stdout_lines.append(stripped)

            stderr_output = proc.stderr.read()
            proc.wait(timeout=10)
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        assert not timed_out.is_set(), f"Subprocess timed out; stderr: {stderr_output}"
        assert proc.returncode == 0, f"stderr: {stderr_output}"
        assert len(stdout_lines) >= 2, f"unexpected stdout: {stdout_lines!r}, stderr: {stderr_output!r}"

        messages = []
        for line in stdout_lines:
            # Every single line on stdout MUST be valid JSON-RPC (no log pollution).
            parsed = json.loads(line)
            assert parsed.get("jsonrpc") == "2.0"
            messages.append(parsed)

        init_resp = next(m for m in messages if m.get("id") == 1)
        assert "策略 A" in init_resp["result"]["instructions"]
        assert "Nano Banana 3" in init_resp["result"]["instructions"]

        tools_resp = next(m for m in messages if m.get("id") == 2)
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        assert "generate_image" in tool_names
