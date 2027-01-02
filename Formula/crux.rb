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
      url "https://github.com/hivecommons/crux/releases/download/v0.7.0/crux_0.7.0_darwin_arm64.tar.gz"
      sha256 "a063ade44f290040a6b2ea3a8bc00cea40a075ce3b59c56bcfd51df7574dd8dd"
    end
    on_intel do
      url "https://github.com/hivecommons/crux/releases/download/v0.7.0/crux_0.7.0_darwin_amd64.tar.gz"
      sha256 "a850fce69c657820f8c50d6dfbc0ebe5d44bd72db1ca7b571faaae99bff444f5"
    end
  end

  on_linux do
    on_arm do
      url "https://github.com/hivecommons/crux/releases/download/v0.7.0/crux_0.7.0_linux_arm64.tar.gz"
      sha256 "abe6e8e4ada850a52643ee97f7ac6f90ef8619082ceb1caacd0a76be07ce24b2"
    end
    on_intel do
      url "https://github.com/hivecommons/crux/releases/download/v0.7.0/crux_0.7.0_linux_amd64.tar.gz"
      sha256 "977914e4365b2b4c741c9fc3a50d89af3e9ae5717fa32fd269c0d43186a6183c"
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

        mkdir -m 700 /tmp/crux-trial
        crux serve --socket /tmp/crux-trial/crux.sock
        crux --server /tmp/crux-trial/crux.sock ps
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
