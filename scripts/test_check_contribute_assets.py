"""Tests for scripts/check-contribute-assets.py."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import tempfile
import threading
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "check-contribute-assets.py"
FORMULA_PATH = REPO_ROOT / "Formula" / "contribute.rb"

SPEC = importlib.util.spec_from_file_location("check_contribute_assets", SCRIPT_PATH)
assert SPEC and SPEC.loader
check_contribute_assets = importlib.util.module_from_spec(SPEC)
import sys

sys.modules[SPEC.name] = check_contribute_assets
SPEC.loader.exec_module(check_contribute_assets)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _FixtureServer:
    def __init__(self, routes: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        self.routes = routes

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self_handler) -> None:
                status, headers, body = routes.get(
                    self_handler.path, (404, {}, b"not found")
                )
                self_handler.send_response(status)
                for k, v in headers.items():
                    self_handler.send_header(k, v)
                if "Content-Length" not in headers and status == 200:
                    self_handler.send_header("Content-Length", str(len(body)))
                self_handler.end_headers()

            def do_GET(self_handler) -> None:
                status, headers, body = routes.get(
                    self_handler.path, (404, {}, b"not found")
                )
                self_handler.send_response(status)
                for k, v in headers.items():
                    self_handler.send_header(k, v)
                if "Content-Length" not in headers and status == 200:
                    self_handler.send_header("Content-Length", str(len(body)))
                self_handler.end_headers()
                if status == 200:
                    self_handler.wfile.write(body)

            def log_message(self_handler, format: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    def __exit__(self, *args: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class ParseFormulaTests(unittest.TestCase):
    def test_parses_committed_contribute_formula(self) -> None:
        assets = check_contribute_assets.parse_contribute_formula(
            FORMULA_PATH.read_text(encoding="utf-8")
        )
        self.assertEqual([a.kind for a in assets], ["manifest", "arm64-sif", "amd64-sif"])
        for asset in assets:
            self.assertTrue(asset.url.startswith("https://"))
            self.assertEqual(len(asset.sha256), 64)

    def test_missing_block_raises(self) -> None:
        with self.assertRaises(ValueError):
            check_contribute_assets.parse_contribute_formula('url "https://example.com"\n')


class ServeCheckTests(unittest.TestCase):
    def _assets(self, base: str, manifest: bytes, arm64: bytes, amd64: bytes) -> list:
        return [
            check_contribute_assets.PinnedAsset(
                "manifest", f"{base}/manifest.sha256", sha256_hex(manifest)
            ),
            check_contribute_assets.PinnedAsset(
                "arm64-sif", f"{base}/arm64.sif", sha256_hex(arm64)
            ),
            check_contribute_assets.PinnedAsset(
                "amd64-sif", f"{base}/amd64.sif", sha256_hex(amd64)
            ),
        ]

    def test_default_mode_verifies_manifest_sha256_and_sif_head(self) -> None:
        manifest = b"abc  hive-contributor-amd64.sif\n"
        arm64 = b"arm64-sif-bytes"
        amd64 = b"amd64-sif-bytes"
        routes = {
            "/manifest.sha256": (200, {}, manifest),
            "/arm64.sif": (302, {"Location": "/cdn/arm64.sif"}, b""),
            "/cdn/arm64.sif": (200, {}, arm64),
            "/amd64.sif": (200, {}, amd64),
        }
        with _FixtureServer(routes) as base:
            lines = check_contribute_assets.check_assets(
                self._assets(base, manifest, arm64, amd64),
                full_sif_checksums=False,
            )
        self.assertEqual(len(lines), 3)
        self.assertIn("GET sha256=", lines[0])
        self.assertIn("HEAD 200 Content-Length=", lines[1])
        self.assertIn("HEAD 200 Content-Length=", lines[2])

    def test_full_sif_checksums_mode_verifies_all_three_digests(self) -> None:
        manifest = b"abc  hive-contributor-amd64.sif\n"
        arm64 = b"arm64-sif-bytes"
        amd64 = b"amd64-sif-bytes"
        routes = {
            "/manifest.sha256": (200, {}, manifest),
            "/arm64.sif": (200, {}, arm64),
            "/amd64.sif": (200, {}, amd64),
        }
        with _FixtureServer(routes) as base:
            lines = check_contribute_assets.check_assets(
                self._assets(base, manifest, arm64, amd64),
                full_sif_checksums=True,
            )
        self.assertTrue(all("GET sha256=" in line for line in lines))

    def test_missing_sif_returns_404_failure(self) -> None:
        manifest = b"abc  hive-contributor-amd64.sif\n"
        arm64 = b"arm64-sif-bytes"
        amd64 = b"amd64-sif-bytes"
        routes = {
            "/manifest.sha256": (200, {}, manifest),
            "/amd64.sif": (200, {}, amd64),
        }
        with _FixtureServer(routes) as base:
            with self.assertRaises(Exception):
                check_contribute_assets.check_assets(
                    self._assets(base, manifest, arm64, amd64),
                    full_sif_checksums=False,
                )

    def test_manifest_checksum_mismatch_fails(self) -> None:
        manifest = b"abc  hive-contributor-amd64.sif\n"
        arm64 = b"arm64-sif-bytes"
        amd64 = b"amd64-sif-bytes"
        routes = {
            "/manifest.sha256": (200, {}, b"tampered"),
            "/arm64.sif": (200, {}, arm64),
            "/amd64.sif": (200, {}, amd64),
        }
        with _FixtureServer(routes) as base:
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                check_contribute_assets.check_assets(
                    self._assets(base, manifest, arm64, amd64),
                    full_sif_checksums=False,
                )

    def test_zero_content_length_on_sif_head_fails(self) -> None:
        manifest = b"abc  hive-contributor-amd64.sif\n"
        arm64 = b"arm64-sif-bytes"
        amd64 = b"amd64-sif-bytes"
        routes = {
            "/manifest.sha256": (200, {}, manifest),
            "/arm64.sif": (200, {"Content-Length": "0"}, b""),
            "/amd64.sif": (200, {}, amd64),
        }
        with _FixtureServer(routes) as base:
            with self.assertRaisesRegex(RuntimeError, "non-positive Content-Length"):
                check_contribute_assets.check_assets(
                    self._assets(base, manifest, arm64, amd64),
                    full_sif_checksums=False,
                )

    def test_sif_checksum_mismatch_in_full_mode_fails(self) -> None:
        manifest = b"abc  hive-contributor-amd64.sif\n"
        arm64 = b"arm64-sif-bytes"
        amd64 = b"amd64-sif-bytes"
        routes = {
            "/manifest.sha256": (200, {}, manifest),
            "/arm64.sif": (200, {}, b"wrong-bytes"),
            "/amd64.sif": (200, {}, amd64),
        }
        with _FixtureServer(routes) as base:
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                check_contribute_assets.check_assets(
                    self._assets(base, manifest, arm64, amd64),
                    full_sif_checksums=True,
                )

    def test_cli_exit_code_nonzero_on_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc = check_contribute_assets.main(
                ["--formula", str(Path(tmp) / "missing.rb")]
            )
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
