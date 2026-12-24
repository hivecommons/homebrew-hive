cask "quorum-companion" do
  version "0.3.0"
  sha256 "fcc82029f5085a2aefa6a74561ac2766a6baadce773a9fc053164f5afbfd3e50"

  url "https://github.com/hivecommons/quorum-companion/releases/download/v#{version}/QuorumCompanion-#{version}-macos-arm64.zip"
  name "Quorum Companion"
  desc "Lets hive's Betty listen to your own meeting app after you confirm consent"
  homepage "https://github.com/hivecommons/quorum-companion"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on arch: :arm64
  # The app's minimumSystemVersion is 14.2, but `depends_on macos:` only
  # accepts macOS release symbols (":sonoma" already means ">= 14"); a "14.2"
  # value fails to load with "unknown or unsupported macOS version" (Homebrew
  # MacOSRequirement.parse). So :sonoma gates the major version and the
  # preflight_steps guard below refuses 14.0/14.1 before the install
  # completes (#498).
  depends_on macos: :sonoma

  app "Quorum Companion.app"

  # `preflight_steps` with a `run` step is Homebrew's declarative
  # install-steps DSL (Cask::Artifact::PreflightSteps / InstallSteps#run):
  # a non-zero exit aborts the install (rolling back already-installed
  # artifacts) and stderr is shown. Keep the 14.2 below in sync with the
  # app's minimumSystemVersion and the caveats text.
  preflight_steps do
    run "/bin/sh",
        args: [
          "-c",
          "v=$(/usr/bin/sw_vers -productVersion); " \
          '[ "$(printf "%s\\n14.2\\n" "$v" | /usr/bin/sort -V | /usr/bin/head -n1)" = "14.2" ] || ' \
          '{ echo "Quorum Companion requires macOS 14.2 or later (found $v)." >&2; exit 1; }',
        ]
  end

  zap trash: [
    "~/Library/Application Support/dev.hivecommons.quorum-companion",
    "~/Library/Caches/dev.hivecommons.quorum-companion",
    "~/Library/WebKit/dev.hivecommons.quorum-companion",
  ]

  caveats <<~EOS
    Quorum Companion is ad-hoc signed and not notarized (no Apple Developer ID).
    On first launch macOS blocks it: open System Settings, Privacy & Security,
    and click "Open Anyway" next to the message about Quorum Companion.

    When you first let Betty listen, allow Microphone and
    Screen & System Audio Recording. macOS may ask again after an update; see
    https://github.com/hivecommons/quorum-companion#install-macos

    Needs macOS 14.2 or later. Create a companion token on your hive at
    <hive URL>/companion/token, then paste the URL and token into Settings.
  EOS
end
