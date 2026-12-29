#!/usr/bin/env bash
# Check an installed Casks/forager.rb on Linux: the app is there in the pinned
# version, and it starts. A cask has no `test do` block, and Forager has no
# --version or --help, so start the real program on a virtual display and wait
# for its background service, as forager's own scripts/flatpak-launch-test.sh
# does. Needs flatpak, xvfb and dbus.
#
# Usage: scripts/test-forager-cask.sh <version pinned by the cask>
set -euo pipefail

version=${1:?the version the cask pins}
app=io.github.hivecommons.Forager
start_seconds=90
settle_seconds=5

# The first release in the app's own metainfo is its version, X.Y.Z without the
# suffix of a pre-release tag. `flatpak info` shows none for v0.1.0-rc1.
files=$(flatpak info --user --show-location "$app")/files/share
metainfo=$(find "$files/metainfo" "$files/appdata" -name "$app.*.xml" 2>/dev/null | head -n 1)
installed=$(grep -o -m 1 '<release version="[^"]*"' "${metainfo:?no metainfo in $files}" | cut -d '"' -f 2)
if [ "$installed" != "${version%%-*}" ]; then
  echo "installed Forager is '$installed', the cask pins $version" >&2
  exit 1
fi

log=$(mktemp)
stop() {
  flatpak kill "$app" 2>/dev/null || true
  rm -f "$log"
}
trap stop EXIT
service_up() { pgrep -f -- '^/app/bin/forager --service' >/dev/null; }

xvfb-run -a dbus-run-session -- flatpak run --user "$app" >"$log" 2>&1 &
launcher=$!
for _ in $(seq "$start_seconds"); do
  service_up && break
  sleep 1
done
sleep "$settle_seconds"
if ! service_up || ! kill -0 "$launcher" 2>/dev/null; then
  echo "Forager did not start and stay up:" >&2
  cat "$log" >&2
  exit 1
fi
echo "Forager $version is installed and starts."
