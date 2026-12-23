"""Comprehensive offline unit, security, budget, and protocol tests for ImageRelay.

Zero real Gemini API calls are made during pytest execution.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from google.genai import errors as genai_errors
from google.genai import types
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import imagerelay  # noqa: E402
import server as root_shim  # noqa: E402
from imagerelay import budget as budget_mod  # noqa: E402
from imagerelay import pricing as pricing_mod  # noqa: E402
from imagerelay import security as security_mod  # noqa: E402
from imagerelay import server as srv  # noqa: E402

# Minimal valid 1x1 PNG bytes.
FAKE_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
FAKE_PNG_B64 = base64.b64encode(FAKE_PNG_BYTES).decode("ascii")
FAKE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _make_usage_metadata() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=42,
        candidates_token_count=1120,
        total_token_count=1162,
        thoughts_token_count=None,
        cached_content_token_count=0,
        prompt_tokens_details=[SimpleNamespace(modality="TEXT", token_count=42)],
        candidates_tokens_details=[SimpleNamespace(modality="IMAGE", token_count=1120)],
        service_tier="standard",
        traffic_type="ON_DEMAND",
    )


def _make_success_response(
    data: bytes = FAKE_PNG_BYTES,
    mime_type: str = "image/png",
    usage_metadata: Any = "default",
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
    meta = _make_usage_metadata() if usage_metadata == "default" else usage_metadata
    return SimpleNamespace(
        prompt_feedback=None,
        candidates=[candidate],
        usage_metadata=meta,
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


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Isolate budget DB, pricing cache, client cache, and optional env vars."""
    srv.close_genai_client()
    srv._cached_budget_guard = None
    srv._cached_budget_config = None
    pricing_mod.reset_pricing_cache()
    db_path = tmp_path / "budget.sqlite3"
    monkeypatch.setenv("IMAGERELAY_BUDGET_DB", str(db_path))
    monkeypatch.setenv("IMAGERELAY_PRICING_CACHE", str(tmp_path / "pricing_cache.json"))
    monkeypatch.setenv("IMAGERELAY_PRICING_LIVE_LOOKUP", "false")
    monkeypatch.delenv("IMAGERELAY_PRICING_URL", raising=False)
    monkeypatch.delenv("IMAGERELAY_PRICING_TTL_SECONDS", raising=False)
    monkeypatch.delenv("IMAGERELAY_PRICING_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("IMAGERELAY_ALLOWED_DIRS", raising=False)
    monkeypatch.delenv("IMAGERELAY_ALLOW_OVERWRITE", raising=False)
    monkeypatch.delenv("IMAGERELAY_VERBOSE_RESPONSE", raising=False)
    monkeypatch.delenv("IMAGERELAY_STATS_LOG", raising=False)
    monkeypatch.delenv("IMAGERELAY_MAX_RESOLUTION", raising=False)
    monkeypatch.delenv("IMAGERELAY_MAX_COST_PER_REQUEST_USD", raising=False)
    monkeypatch.delenv("IMAGERELAY_DAILY_MAX_IMAGES", raising=False)
    monkeypatch.delenv("IMAGERELAY_DAILY_MAX_USD", raising=False)
    monkeypatch.delenv("IMAGERELAY_MAX_CONCURRENT", raising=False)
    monkeypatch.delenv("IMAGERELAY_MAX_REF_IMAGES", raising=False)
    monkeypatch.delenv("IMAGERELAY_MAX_REF_IMAGE_MB", raising=False)
    monkeypatch.delenv("IMAGERELAY_MAX_REF_TOTAL_MB", raising=False)
    monkeypatch.delenv("IMAGERELAY_HTTP_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_IMAGE_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_IMAGE_TIMEOUT_SECONDS", raising=False)
    yield db_path
    srv.close_genai_client()
    pricing_mod.reset_pricing_cache()


@pytest.fixture
def fake_api_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = "AIzaSyFakeTestSecretKey_1234567890"
    monkeypatch.setenv("GEMINI_API_KEY", key)
    return key


class TestSchemaBrandingAndCompatibility:
    def test_branding_and_lean_instructions(self) -> None:
        assert srv.mcp.name == "ImageRelay"
        assert imagerelay.__version__ == "0.2.0"
        instructions = srv.mcp.instructions or ""
        assert "ImageRelay" in instructions
        assert "1K" in instructions
        assert "$0.034" in instructions
        assert len(instructions) < 600

    async def test_tool_schema_is_lean_and_omits_output_schema(self) -> None:
        tools = await srv.mcp.list_tools()
        assert len(tools) == 1
        tool = tools[0]
        assert tool.name == "generate_image"
        assert tool.output_schema is None
        props = tool.input_schema["properties"]
        for field in (
            "prompt",
            "output_path",
            "aspect_ratio",
            "image_size",
            "reference_image_paths",
            "overwrite",
        ):
            assert field in props
        assert set(tool.input_schema.get("required", [])) == {"prompt", "output_path"}
        assert props["aspect_ratio"]["default"] == "16:9"
        assert props["image_size"]["default"] == "1K"
        assert props["overwrite"]["default"] is False

    def test_root_shim_reexports_and_legacy_cli_notice(
        self, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
    ) -> None:
        assert root_shim.mcp is srv.mcp
        assert root_shim.generate_image is srv.generate_image
        with patch.object(srv, "main") as mock_main:
            with caplog.at_level("WARNING", logger="imagerelay"):
                srv.main_legacy(["--transport", "stdio"])
        mock_main.assert_called_once_with(["--transport", "stdio"])
        assert capsys.readouterr().out == ""
        assert "deprecated" in caplog.text.lower()


class TestPricingAndGeneration:
    @pytest.mark.parametrize(
        ("size", "expected_usd"),
        [
            ("1K", 0.0336),
            ("2K", 0.0504),
            ("4K", 0.1130),
        ],
    )
    def test_verified_nano_banana_3_pricing(self, size: str, expected_usd: float) -> None:
        est = pricing_mod.estimate_image_cost("gemini-nano-banana-3", size)
        assert est.estimated_usd == expected_usd
        est_prefixed = pricing_mod.estimate_image_cost("models/gemini-nano-banana-3", size)
        assert est_prefixed.estimated_usd == expected_usd

    def test_unknown_model_falls_back_to_default_tier_price(self) -> None:
        est_1k = pricing_mod.estimate_image_cost("future-custom-model", "1K")
        assert est_1k.estimated_usd == 0.0336
        assert est_1k.source == "default_fallback"
        assert "fallback" in est_1k.pricing_basis.lower()

        est_2k = pricing_mod.estimate_image_cost("future-custom-model", "2K")
        assert est_2k.estimated_usd == 0.0504
        assert est_2k.source == "default_fallback"

        est_4k = pricing_mod.estimate_image_cost("future-custom-model", "4K")
        assert est_4k.estimated_usd == 0.1130
        assert est_4k.source == "default_fallback"

    def test_live_pricing_lookup_cache_ttl_and_fallback(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("IMAGERELAY_PRICING_LIVE_LOOKUP", "true")
        monkeypatch.setenv("IMAGERELAY_PRICING_TTL_SECONDS", "60")
        cache_file = tmp_path / "pricing_cache.json"
        monkeypatch.setenv("IMAGERELAY_PRICING_CACHE", str(cache_file))

        sample_catalog = {
            "gemini-nano-banana-3": {
                "mode": "image_generation",
                "output_cost_per_image_token": 4e-05,  # $40/1M -> 1K = 0.0448
                "output_cost_per_image": 0.0448,
            },
            "gemini/gemini-3-pro-image": {
                "mode": "image_generation",
                "output_cost_per_image_token": 0.00012,  # 2K = 0.2016
            },
            "gemini-tiered-image": {
                "mode": "image_generation",
                "output_cost_per_image_2K": 0.075,
            },
            "openai/gpt-4o": {
                "mode": "chat",
                "output_cost_per_token": 1e-05,
            },
        }
        mock_resp = MagicMock()
        mock_resp.json.return_value = sample_catalog
        mock_resp.raise_for_status.return_value = None

        with patch.object(pricing_mod.httpx2, "get", return_value=mock_resp) as mock_get:
            # 1. Direct key lookup via output_cost_per_image_token
            e1 = pricing_mod.estimate_image_cost("gemini-nano-banana-3", "1K")
            assert e1.source == "live"
            assert e1.estimated_usd == 0.0448
            assert mock_get.call_count == 1
            assert cache_file.is_file()
            # Unrelated chat models must be filtered out of disk cache.
            disk_payload = json.loads(cache_file.read_text(encoding="utf-8"))
            assert "openai/gpt-4o" not in disk_payload["models"]

            # 2. Second lookup hits memory cache (gemini/ prefix + tier field)
            e2 = pricing_mod.estimate_image_cost("gemini-3-pro-image", "2K")
            assert e2.source == "cache"
            assert e2.estimated_usd == 0.2016
            e3 = pricing_mod.estimate_image_cost("gemini-tiered-image", "2K")
            assert e3.source == "cache"
            assert e3.estimated_usd == 0.075
            assert mock_get.call_count == 1

            # 3. Clearing memory cache reads from disk cache without network call
            pricing_mod.reset_pricing_cache()
            e4 = pricing_mod.estimate_image_cost("gemini-nano-banana-3", "1K")
            assert e4.source == "cache"
            assert e4.estimated_usd == 0.0448
            assert mock_get.call_count == 1

            # 4. Expired TTL triggers a fresh fetch
            expired_payload = json.loads(cache_file.read_text(encoding="utf-8"))
            expired_payload["fetched_at"] = time.time() - 3600
            cache_file.write_text(json.dumps(expired_payload), encoding="utf-8")
            pricing_mod.reset_pricing_cache()
            e5 = pricing_mod.estimate_image_cost("gemini-nano-banana-3", "1K")
            assert e5.source == "live"
            assert mock_get.call_count == 2

        # 5. Network failure falls back cleanly to default_model / default_fallback
        pricing_mod.reset_pricing_cache()
        cache_file.unlink(missing_ok=True)
        with patch.object(pricing_mod.httpx2, "get", side_effect=RuntimeError("offline")):
            ef_known = pricing_mod.estimate_image_cost("gemini-nano-banana-3", "1K")
            assert ef_known.source == "default_model"
            assert ef_known.estimated_usd == 0.0336
            ef_unknown = pricing_mod.estimate_image_cost("brand-new-model-x", "1K")
            assert ef_unknown.source == "default_fallback"
            assert ef_unknown.estimated_usd == 0.0336

    async def test_compact_json_result_atomic_write_and_no_base64(
        self,
        fake_api_key: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        output_file = tmp_path / "nested" / "deep" / "art.png"
        mock_client = _mock_client()

        with patch.object(srv.genai, "Client", return_value=mock_client) as mock_ctor:
            result_str = await srv.generate_image(
                prompt="Sunlit architectural studio.",
                output_path=str(output_file),
            )

        # File saved cleanly with zero leftover .tmp files.
        assert output_file.is_file()
        assert output_file.read_bytes() == FAKE_PNG_BYTES
        assert list(output_file.parent.glob("*.tmp")) == []

        # Client configured with v1beta, 180_000ms timeout, and retries disabled (attempts=1).
        _, ctor_kwargs = mock_ctor.call_args
        http_opts = ctor_kwargs["http_options"]
        assert http_opts.api_version == "v1beta"
        assert http_opts.timeout == 180_000
        assert http_opts.retry_options.attempts == 1

        # Compact JSON payload only.
        parsed = json.loads(result_str)
        assert set(parsed.keys()) == {"path", "size", "estimated_usd"}
        assert parsed["path"] == str(output_file.resolve())
        assert parsed["size"] == "1K"
        assert parsed["estimated_usd"] == 0.0336
        assert FAKE_PNG_B64 not in result_str

        # Stdout must stay empty.
        assert capsys.readouterr().out == ""

    async def test_verbose_mode_and_stats_log_include_usage_metadata(
        self,
        fake_api_key: str,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        stats_file = tmp_path / "stats.jsonl"
        monkeypatch.setenv("IMAGERELAY_VERBOSE_RESPONSE", "true")
        monkeypatch.setenv("IMAGERELAY_STATS_LOG", str(stats_file))
        output_file = tmp_path / "verbose.png"
        mock_client = _mock_client()

        with patch.object(srv.genai, "Client", return_value=mock_client):
            result_str = await srv.generate_image(
                prompt="Editorial ceramic cup.",
                output_path=str(output_file),
                image_size=" 2k ",
                aspect_ratio=" 1:1 ",
            )

        parsed = json.loads(result_str)
        assert parsed["size"] == "2K"
        assert parsed["aspect_ratio"] == "1:1"
        assert parsed["estimated_usd"] == 0.0504
        assert parsed["usage"]["prompt_token_count"] == 42
        assert parsed["usage"]["candidates_token_count"] == 1120
        assert parsed["usage"]["total_token_count"] == 1162
        assert parsed["usage"]["thoughts_token_count"] is None
        assert parsed["usage"]["candidates_tokens_details"] == [
            {"modality": "IMAGE", "token_count": 1120}
        ]

        lines = stats_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        logged = json.loads(lines[0])
        assert logged["status"] == "ok"
        assert logged["usage"]["total_token_count"] == 1162

    async def test_missing_usage_metadata_reports_none_without_fabrication(
        self,
        fake_api_key: str,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("IMAGERELAY_VERBOSE_RESPONSE", "true")
        output_file = tmp_path / "no_meta.png"
        mock_client = _mock_client(response=_make_success_response(usage_metadata=None))

        with patch.object(srv.genai, "Client", return_value=mock_client):
            parsed = json.loads(
                await srv.generate_image(prompt="Simple icon.", output_path=str(output_file))
            )

        assert parsed["usage"]["prompt_token_count"] is None
        assert parsed["usage"]["candidates_token_count"] is None
        assert parsed["usage"]["total_token_count"] is None

    async def test_model_override_uses_default_fallback_cost(
        self,
        fake_api_key: str,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("GEMINI_IMAGE_MODEL", "custom-image-model-x")
        monkeypatch.setenv("IMAGERELAY_VERBOSE_RESPONSE", "true")
        output_file = tmp_path / "custom.png"
        mock_client = _mock_client()
        with patch.object(srv.genai, "Client", return_value=mock_client):
            parsed = json.loads(
                await srv.generate_image(prompt="Test.", output_path=str(output_file))
            )
        assert parsed["estimated_usd"] == 0.0336
        assert parsed["pricing_source"] == "default_fallback"

    async def test_client_reuse_and_close_lifecycle(
        self, fake_api_key: str, tmp_path: Path
    ) -> None:
        mock_client = _mock_client()
        with patch.object(srv.genai, "Client", return_value=mock_client) as mock_ctor:
            await srv.generate_image(prompt="First.", output_path=str(tmp_path / "a.png"))
            await srv.generate_image(prompt="Second.", output_path=str(tmp_path / "b.png"))
        assert mock_ctor.call_count == 1
        srv.close_genai_client()
        mock_client.close.assert_called_once()


class TestFilesystemAndReferenceSecurity:
    async def test_overwrite_protection_and_override(
        self, fake_api_key: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        target = tmp_path / "existing.png"
        target.write_bytes(b"ORIGINAL")
        mock_client = _mock_client()

        with patch.object(srv.genai, "Client", return_value=mock_client):
            with pytest.raises(ToolError, match="overwrite"):
                await srv.generate_image(prompt="New art.", output_path=str(target))
            # API must NOT have been called when rejected.
            assert mock_client.models.generate_content.call_count == 0
            assert target.read_bytes() == b"ORIGINAL"

            await srv.generate_image(
                prompt="New art.", output_path=str(target), overwrite=True
            )
            assert target.read_bytes() == FAKE_PNG_BYTES

            target.write_bytes(b"SECOND")
            monkeypatch.setenv("IMAGERELAY_ALLOW_OVERWRITE", "true")
            await srv.generate_image(prompt="Third.", output_path=str(target))
            assert target.read_bytes() == FAKE_PNG_BYTES

    def test_allowed_dirs_traversal_and_symlink_escape(self, tmp_path: Path) -> None:
        allowed = tmp_path / "workspace"
        outside = tmp_path / "secret"
        allowed.mkdir()
        outside.mkdir()
        roots = security_mod.parse_allowed_dirs(str(allowed))

        # Traversal blocked
        with pytest.raises(ToolError, match="outside allowed directories"):
            security_mod.validate_output_path(
                str(allowed / ".." / "secret" / "evil.png"),
                overwrite=False,
                allow_overwrite_env=False,
                allowed_dirs=roots,
            )

        # Symlink escape blocked (skip cleanly if OS forbids symlinks without elevation).
        link = allowed / "escape_link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("OS does not permit creating symlinks in this environment")

        with pytest.raises(ToolError, match="outside allowed directories"):
            security_mod.validate_output_path(
                str(link / "evil.png"),
                overwrite=False,
                allow_overwrite_env=False,
                allowed_dirs=roots,
            )

    def test_reference_image_limits_and_magic_bytes(self, tmp_path: Path) -> None:
        png = tmp_path / "a.png"
        jpg = tmp_path / "b.jpg"
        fake = tmp_path / "spoofed.png"
        png.write_bytes(FAKE_PNG_BYTES)
        jpg.write_bytes(FAKE_JPEG_BYTES)
        fake.write_text("not really an image", encoding="utf-8")

        loaded = security_mod.load_reference_images([str(png), str(jpg)], allowed_dirs=[])
        assert [m for _, m in loaded] == ["image/png", "image/jpeg"]

        # Magic bytes reject spoofed extension
        with pytest.raises(ToolError, match="magic-byte"):
            security_mod.load_reference_images([str(fake)], allowed_dirs=[])

        # Count limit
        with pytest.raises(ToolError, match="Too many reference images"):
            security_mod.load_reference_images([str(png), str(jpg)], allowed_dirs=[], max_count=1)

        # Per-file size limit checked before read
        with pytest.raises(ToolError, match="exceeds per-file limit"):
            security_mod.load_reference_images([str(png)], allowed_dirs=[], max_file_bytes=10)

        # Total size limit
        with pytest.raises(ToolError, match="total size limit"):
            security_mod.load_reference_images(
                [str(png), str(jpg)],
                allowed_dirs=[],
                max_file_bytes=1024,
                max_total_bytes=len(FAKE_PNG_BYTES) + 2,
            )


class TestBudgetAndErrorRedaction:
    def test_budget_limits_and_concurrent_atomicity(self, tmp_path: Path) -> None:
        cfg = budget_mod.BudgetConfig(
            max_resolution="2K",
            max_cost_per_request_usd=0.06,
            daily_max_images=2,
            daily_max_usd=0.10,
            max_concurrent=4,
            db_path=tmp_path / "atomic.sqlite3",
        )
        guard = budget_mod.BudgetGuard(cfg)

        # Resolution cap
        with pytest.raises(ToolError, match="IMAGERELAY_MAX_RESOLUTION"):
            guard.acquire(model="gemini-nano-banana-3", image_size="4K", estimated_usd=0.113)

        # Per-request cost cap
        with pytest.raises(ToolError, match="IMAGERELAY_MAX_COST_PER_REQUEST_USD"):
            guard.acquire(model="gemini-nano-banana-3", image_size="2K", estimated_usd=0.09)

        # 8 threads race for 2 allowed daily slots: strictly 2 must succeed.
        successes: list[budget_mod.BudgetReservation] = []
        failures: list[Exception] = []
        barrier = threading.Barrier(8)
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            try:
                res = guard.acquire(
                    model="gemini-nano-banana-3", image_size="1K", estimated_usd=0.0336
                )
                with lock:
                    successes.append(res)
            except Exception as exc:
                with lock:
                    failures.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(successes) == 2
        assert len(failures) == 6
        assert guard.daily_usage()[0] == 2

        # Uncertain status stays counted; released status frees slot.
        guard.mark_uncertain(successes[0])
        assert guard.daily_usage()[0] == 2
        guard.release(successes[1])
        assert guard.daily_usage()[0] == 1

    def test_concurrency_semaphore_blocks_excess_inflight(self, tmp_path: Path) -> None:
        guard = budget_mod.BudgetGuard(
            budget_mod.BudgetConfig(max_concurrent=1, db_path=tmp_path / "sem.sqlite3")
        )
        r1 = guard.acquire(model="gemini-nano-banana-3", image_size="1K", estimated_usd=0.0336)
        with pytest.raises(ToolError, match="Concurrency limit"):
            guard.acquire(model="gemini-nano-banana-3", image_size="1K", estimated_usd=0.0336)
        guard.commit(r1)
        r2 = guard.acquire(model="gemini-nano-banana-3", image_size="1K", estimated_usd=0.0336)
        guard.release(r2)

    async def test_errors_redact_api_key_and_handle_budget_actions(
        self, fake_api_key: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # 400 error echoing secret must be redacted AND reservation released.
        err_400 = genai_errors.APIError(
            400, {"error": {"code": 400, "message": f"bad key {fake_api_key}"}}
        )
        with patch.object(srv.genai, "Client", return_value=_mock_client(side_effect=err_400)):
            with pytest.raises(ToolError) as exc_info:
                await srv.generate_image(prompt="Test.", output_path=str(tmp_path / "e1.png"))
        assert fake_api_key not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)
        assert srv._get_budget_guard().daily_usage()[0] == 0

        # Reset cached client so the next mock client is picked up.
        srv.close_genai_client()

        # Timeout marks reservation uncertain (remains counted).
        with patch.object(
            srv.genai, "Client", return_value=_mock_client(side_effect=TimeoutError("boom"))
        ):
            with pytest.raises(ToolError, match="timed out"):
                await srv.generate_image(prompt="Test.", output_path=str(tmp_path / "e2.png"))
        assert srv._get_budget_guard().daily_usage()[0] == 1
        assert capsys.readouterr().out == ""


class TestHttpSecurityAndAssets:
    def test_bearer_auth_middleware(self) -> None:
        async def ok_endpoint(request: Any) -> JSONResponse:
            return JSONResponse({"status": "ok"})

        app = srv.BearerAuthMiddleware(
            Starlette(routes=[Route("/mcp", ok_endpoint)]),
            token="super-secret-token",
        )
        client = TestClient(app)
        assert client.get("/mcp").status_code == 401
        assert client.get("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert (
            client.get("/mcp", headers={"Authorization": "Bearer super-secret-token"}).status_code
            == 200
        )

    def test_non_loopback_http_requires_allowed_dirs_and_auth(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.delenv("IMAGERELAY_ALLOWED_DIRS", raising=False)
        with pytest.raises(SystemExit, match="IMAGERELAY_ALLOWED_DIRS"):
            srv._validate_http_security("0.0.0.0", "tok", False)

        monkeypatch.setenv("IMAGERELAY_ALLOWED_DIRS", str(tmp_path))
        with pytest.raises(SystemExit, match="authentication"):
            srv._validate_http_security("0.0.0.0", None, False)

        # Loopback works without extra flags.
        srv._validate_http_security("127.0.0.1", None, False)

    def test_brand_assets_and_readme_relative_links(self) -> None:
        banner = PROJECT_ROOT / "assets" / "banner.webp"
        logo = PROJECT_ROOT / "assets" / "logo.svg"
        assert banner.is_file()
        assert banner.stat().st_size < 500 * 1024
        header = banner.read_bytes()[:12]
        assert header[:4] == b"RIFF" and header[8:12] == b"WEBP"
        assert logo.is_file()
        assert "<svg" in logo.read_text(encoding="utf-8")

        for readme_name in ("README.md", "README.zh-CN.md"):
            content = (PROJECT_ROOT / readme_name).read_text(encoding="utf-8")
            assert "assets/banner.webp" in content
            assert "Tommie-P-xl/ImageRelay" in content


class TestStdioProtocolCleanliness:
    def test_stdio_subprocess_handshake_has_clean_jsonrpc_stdout(self) -> None:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("GEMINI_API_KEY", None)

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
        watchdog = threading.Timer(
            20.0, lambda: (timed_out.set(), proc.kill() if proc.poll() is None else None)
        )
        watchdog.start()

        stdout_lines: list[str] = []
        stderr_output = ""
        try:
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

            def _read_next() -> str:
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        return ""
                    stripped = line.strip()
                    if stripped:
                        stdout_lines.append(stripped)
                        return stripped

            proc.stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "pytest", "version": "0.2.0"},
                        },
                    }
                )
                + "\n"
            )
            proc.stdin.flush()
            assert _read_next()

            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
            proc.stdin.flush()
            assert _read_next()

            proc.stdin.close()
            for extra in proc.stdout:
                if extra.strip():
                    stdout_lines.append(extra.strip())
            stderr_output = proc.stderr.read()
            proc.wait(timeout=10)
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        assert not timed_out.is_set(), f"Timed out; stderr={stderr_output}"
        assert proc.returncode == 0, f"stderr={stderr_output}"
        assert len(stdout_lines) >= 2

        msgs = [json.loads(line) for line in stdout_lines]
        init_resp = next(m for m in msgs if m.get("id") == 1)
        assert init_resp["result"]["serverInfo"]["name"] == "ImageRelay"
        assert "ImageRelay" in init_resp["result"]["instructions"]

        tools_resp = next(m for m in msgs if m.get("id") == 2)
        tools = tools_resp["result"]["tools"]
        assert [t["name"] for t in tools] == ["generate_image"]
        assert "outputSchema" not in tools[0]
