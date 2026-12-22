#!/usr/bin/env bash
# Validate an installed quorum-companion app bundle (#502).
#
# `brew fetch` proves the pinned archive downloads and matches its sha256;
# it proves nothing about the app inside. This script checks the bundle the
# cask actually installed: the main executable exists, every binary in
# Contents/MacOS is an arm64 Mach-O (the cask is arm64-only), and the ad-hoc
# signature still verifies — a truncated or repacked archive that happens to
# match the pinned checksum breaks the code-directory seal and fails here.
#
# Usage: validate-quorum-companion-bundle.sh <path to Quorum Companion.app>

set -euo pipefail

app="${1:?usage: validate-quorum-companion-bundle.sh <Quorum Companion.app>}"
exe="$app/Contents/MacOS/quorum-companion"

[ -d "$app" ] || { echo "no app bundle at $app" >&2; exit 1; }
[ -x "$exe" ] || { echo "missing main executable: $exe" >&2; exit 1; }

for bin in "$app/Contents/MacOS"/*; do
  [ -f "$bin" ] || continue
  info="$(file "$bin")"
  echo "$info"
  case "$info" in
    *Mach-O*arm64*) ;;
    *) echo "not an arm64 Mach-O executable: $bin" >&2; exit 1 ;;
  esac
done

codesign --verify "$app"
echo "OK: $app is an arm64 app bundle with an intact signature"
