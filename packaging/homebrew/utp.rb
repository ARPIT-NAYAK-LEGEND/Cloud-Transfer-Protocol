class Utp < Formula
  desc "Universal Cloud Transfer Protocol (UTP) - Direct 0-Disk High-Speed Cloud-to-Cloud Pipeline"
  homepage "https://github.com/ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol"
  version "2.6.3"
  license "MIT"

  on_macos do
    url "https://github.com/ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol/releases/download/v2.6.3/utp-macos.tar.gz"
    sha256 "ff31a6fab3746115350edca7f6ef15cec6197fa5a3baa31d0fd8211b9c1e75e8"
  end

  on_linux do
    url "https://github.com/ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol/releases/download/v2.6.3/utp-linux-x64.tar.gz"
    sha256 "2903426c98154bd677b2c5b0434f3d369db9c0dde9cfe2eae0f31fd547dc3e7e"
  end

  depends_on "curl"
  depends_on "openssl@3"
  depends_on "sqlite"

  def install
    bin.install "utp"
    bin.install "utpd"
  end

  test do
    system "#{bin}/utp", "--help"
  end
end
