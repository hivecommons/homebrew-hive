cask "forager" do
  arch arm: "aarch64", intel: "x86_64"

  version "0.1.0-rc1"
  sha256 arm64_linux:  "e6c0548773349d7662829b31dab8d3ddd348795820cc39f87029c9b1130eb2a2",
         x86_64_linux: "3bbb71c1521447e778a54db1cf50126d98236acec9f411981b659421c0c19059"

  url "https://github.com/hivecommons/forager/releases/download/v#{version}/Forager-#{arch}.flatpak"
  name "Forager"
  desc "Desktop app that lends your AI subscription to an open source project"
  homepage "https://github.com/hivecommons/forager"

  depends_on :linux
  container type: :naked

  # Forager is released as a Flatpak bundle, and Homebrew has no stanza for one,
  # so hand the bundle to the system's flatpak. The bundle takes its GNOME
  # runtime from Flathub; Forager itself does not come from there. --reinstall
  # replaces a copy the user installed from the bundle by hand.
  installer script: {
    executable: "/bin/sh",
    args:       [
      "-euc",
      <<~SH,
        if ! [ -x /usr/bin/flatpak ]; then
          echo "Forager needs Flatpak: install the flatpak package of your distribution first." >&2
          exit 1
        fi
        /usr/bin/flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
        exec /usr/bin/flatpak install --user --noninteractive --reinstall "$1"
      SH
      "sh",
      "#{staged_path}/Forager-#{arch}.flatpak",
    ],
  }

  # Not must_succeed: the user may already have removed the app with flatpak.
  uninstall script: {
    executable:   "/usr/bin/flatpak",
    args:         ["uninstall", "--user", "--noninteractive", "io.github.hivecommons.Forager"],
    must_succeed: false,
  }

  zap trash: "~/.var/app/io.github.hivecommons.Forager"

  caveats <<~EOS
    Start Forager from your app list, or with
      flatpak run io.github.hivecommons.Forager

    Before you uninstall it, choose Quit Forager in its window: closing the
    window leaves it running in the background.
  EOS
end
