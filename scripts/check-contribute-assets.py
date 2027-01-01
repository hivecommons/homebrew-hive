#!/usr/bin/env python3
"""Verify that the release assets pinned by Formula/contribute.rb are served.

By default, downloads and SHA-256 verifies the small `.sha256` manifest and
performs HTTP HEAD checks (status 200 and non-zero Content-Length, following
redirects) on the two ~1.8 GB SIF assets. With --full-sif-checksums, streams
both SIFs and verifies their full SHA-256 digests without writing them to disk.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import http.client
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

DEFAULT_FORMULA = Path(__file__).resolve().parent.parent / "Formula" / "contribute.rb"
CHUNK_SIZE = 1024 * 1024
USER_AGENT = "homebrew-hive-contribute-serve-check/1.0"

_URL_SHA_RE = re.compile(
    r'url\s+"([^"]+)"\s*\n(?:[ \t]*version\s+"[^"]+"\s*\n)?[ \t]*sha256\s+"([0-9a-f]{64})"',
    re.MULTILINE,
)


@dataclass(frozen=True)
class PinnedAsset:
    kind: str
    url: str
    sha256: str


def parse_contribute_formula(text: str) -> list[PinnedAsset]:
    """Extract the manifest, arm64 SIF, and amd64 SIF assets from Formula/contribute.rb."""
    top_match = re.search(
        r'^\s*url\s+"([^"]+)"\s*\n\s*version\s+"[^"]+"\s*\n\s*sha256\s+"([0-9a-f]{64})"',
        text,
        re.MULTILINE,
    )
    if not top_match:
        raise ValueError("Could not parse top-level manifest url/sha256 from formula")

    arm_block = re.search(r"on_arm\s+do\s+(.*?)\s+end", text, re.DOTALL)
    if not arm_block:
        raise ValueError("Could not find on_arm block in formula")
    arm_match = _URL_SHA_RE.search(arm_block.group(1))
    if not arm_match:
        raise ValueError("Could not parse arm64 SIF url/sha256 from on_arm block")

    intel_block = re.search(r"on_intel\s+do\s+(.*?)\s+end", text, re.DOTALL)
    if not intel_block:
        raise ValueError("Could not find on_intel block in formula")
    intel_match = _URL_SHA_RE.search(intel_block.group(1))
    if not intel_match:
        raise ValueError("Could not parse amd64 SIF url/sha256 from on_intel block")

    return [
        PinnedAsset(kind="manifest", url=top_match.group(1), sha256=top_match.group(2)),
        PinnedAsset(kind="arm64-sif", url=arm_match.group(1), sha256=arm_match.group(2)),
        PinnedAsset(kind="amd64-sif", url=intel_match.group(1), sha256=intel_match.group(2)),
    ]


def verify_sha256_get(url: str, expected_sha256: str, timeout: float = 120.0) -> int:
    """Stream url via HTTP GET and verify its SHA-256 matches expected_sha256."""
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT})
    hasher = hashlib.sha256()
    total_bytes = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"GET {url} returned HTTP {resp.status}")
        while True:
            chunk = resp.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            total_bytes += len(chunk)
    actual = hasher.hexdigest()
    if actual != expected_sha256:
        raise RuntimeError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}"
        )
    return total_bytes


def verify_head(url: str, timeout: float = 30.0) -> int:
    """Perform HTTP HEAD (following redirects) and verify status 200 and Content-Length > 0."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HEAD {url} returned HTTP {resp.status}")
        raw_len = resp.headers.get("Content-Length")
        if raw_len is None:
            raise RuntimeError(f"HEAD {url} missing Content-Length header")
        try:
            content_length = int(raw_len)
        except ValueError as exc:
            raise RuntimeError(f"HEAD {url} invalid Content-Length {raw_len!r}") from exc
        if content_length <= 0:
            raise RuntimeError(f"HEAD {url} returned non-positive Content-Length {content_length}")
        return content_length


def check_assets(
    assets: list[PinnedAsset],
    full_sif_checksums: bool = False,
    head_timeout: float = 30.0,
    get_timeout: float = 120.0,
) -> list[str]:
    """Check all pinned assets; return human-readable status lines or raise on failure."""
    results: list[str] = []
    for asset in assets:
        if asset.kind == "manifest" or full_sif_checksums:
            size = verify_sha256_get(asset.url, asset.sha256, timeout=get_timeout)
            results.append(
                f"OK {asset.kind}: GET sha256={asset.sha256[:12]}... ({size} bytes) {asset.url}"
            )
        else:
            size = verify_head(asset.url, timeout=head_timeout)
            results.append(
                f"OK {asset.kind}: HEAD 200 Content-Length={size} {asset.url}"
            )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--formula",
        type=Path,
        default=DEFAULT_FORMULA,
        help="Path to Formula/contribute.rb",
    )
    parser.add_argument(
        "--full-sif-checksums",
        action="store_true",
        help="Download and SHA-256 verify both SIF assets instead of HEAD Content-Length checks.",
    )
    args = parser.parse_args(argv)

    try:
        text = args.formula.read_text(encoding="utf-8")
        assets = parse_contribute_formula(text)
        for line in check_assets(assets, full_sif_checksums=args.full_sif_checksums):
            print(line)
    except (OSError, ValueError, RuntimeError, urllib.error.URLError, http.client.HTTPException) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
