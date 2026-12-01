# typed: false
# frozen_string_literal: true

# Hand-maintained formula: not produced by scripts/generate-formula.py.
# See Formula/README.md for the ownership split and the release checklist.
class Hotshot < Formula
  desc "Screenshot-to-path menu-bar helper for AI coding terminals"
  homepage "https://github.com/hivecommons/hotshot"
  url "https://github.com/hivecommons/hotshot/archive/refs/tags/v0.2.1.tar.gz"
  sha256 "d36d56b60768ab950fb1210bb88830b4cb4d47a61805a04b5e4c577e090f2242"
  license "Apache-2.0"

  depends_on xcode: ["15.0", :build]
  depends_on macos: :ventura

  def install
    system "swift", "build", "-c", "release", "--disable-sandbox"
    bin.install ".build/release/hotshot"
  end

  def caveats
    <<~EOS
      This formula installs only the `hotshot` command-line binary. Run it as

        hotshot &

      to start the menu-bar app; macOS asks for Accessibility permission the
      first time (System Settings > Privacy & Security). A double-clickable
      Hotshot.app bundle is not shipped by this formula: build one from a
      source checkout with `scripts/bundle.sh` (see the upstream README).
    EOS
  end

  test do
    # hotshot is a menu-bar app with no --version/--help flag; invoking it
    # starts an NSApplication run loop, which cannot run in a test sandbox.
    assert_predicate bin/"hotshot", :executable?
    assert_match "Mach-O", shell_output("file #{bin}/hotshot")
  end
end
