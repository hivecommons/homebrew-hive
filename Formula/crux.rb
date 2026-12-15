# typed: false
# frozen_string_literal: true

# Hand-maintained formula: not produced by scripts/generate-formula.py.
# See Formula/README.md for the ownership split and the release checklist.
class Crux < Formula
  desc "Governed AI agent runtime from Hive: run, observe and control agents"
  homepage "https://github.com/hivecommons/crux"
  license "Apache-2.0"

  depends_on "tmux"

  on_macos do
    on_arm do
      url "https://github.com/hivecommons/crux/releases/download/v0.5.0/crux_0.5.0_darwin_arm64.tar.gz"
      sha256 "66012f4c5a2e57545883184b1b543e2246dd23bd0c8703289cdcd80af7d2aba9"
    end
    on_intel do
      url "https://github.com/hivecommons/crux/releases/download/v0.5.0/crux_0.5.0_darwin_amd64.tar.gz"
      sha256 "09b0408fa349b72707d863cc3b6dc819816308a9d905b46541035b8301b32c96"
    end
  end

  on_linux do
    on_arm do
      url "https://github.com/hivecommons/crux/releases/download/v0.5.0/crux_0.5.0_linux_arm64.tar.gz"
      sha256 "e8f518829578d005b7d558730009a591b781615b2e859b905045e68e753fe996"
    end
    on_intel do
      url "https://github.com/hivecommons/crux/releases/download/v0.5.0/crux_0.5.0_linux_amd64.tar.gz"
      sha256 "303db0f2e36fd9b47a76441da6f95908740fd732f68d38bb42ba3b6d85f09f59"
    end
  end

  def install
    bin.install "crux"
  end

  def caveats
    <<~EOS
      crux is developed in hivecommons/crux, the source of truth
      since crux#192 (the hive-side mirror was retired in hivecommons/hive#23890).
      File issues and pull requests in hivecommons/crux.

        crux serve --socket /tmp/crux.sock
        crux --server /tmp/crux.sock ps
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/crux --version")
    sock = testpath/"s.sock"
    log = testpath/"serve.log"
    pid = spawn bin/"crux", "serve", "--socket", sock, out: log.to_s, err: [:child, :out]
    begin
      50.times do
        break if sock.exist?

        sleep 0.2
      end
      assert_path_exists sock, "crux serve did not create #{sock}:\n#{log.read}"
      assert_match "NAME", shell_output("#{bin}/crux --server #{sock} ps")
    ensure
      begin
        Process.kill("INT", pid)
      rescue Errno::ESRCH
        # The server may have exited before creating its socket.
      end
      Process.wait(pid)
    end
  end
end
