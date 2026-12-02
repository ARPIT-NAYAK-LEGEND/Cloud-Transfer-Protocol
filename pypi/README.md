# Universal Cloud Transfer Protocol (UTP)

**Zero-Disk Cloud-to-Cloud Transfer, Direct Web Ingestion, Media Streaming & Sync Engine**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol/blob/PROJECTS/LICENSE)
[![Official Portal](https://img.shields.io/badge/Official%20Site-ctp.arpitnayak.tech-FF5B1F.svg)](https://ctp.arpitnayak.tech)
[![Release](https://img.shields.io/badge/Release-v2.6.3--pro-cyan.svg)](https://github.com/ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol/releases)

UTP (`utp-engine`) streams files directly across cloud storage drives and HTTP/HTTPS URLs through bounded **volatile RAM ring buffers** over TLS 1.3 — writing **0 bytes** to local disk.

## Installation

```bash
pip install utp-engine
```

Or install cleanly in an isolated environment:

```bash
pipx install utp-engine
# or
uv tool install utp-engine
```

Installing `utp-engine` provides `utp`, `ctp`, `utp-engine`, `utpd`, and `utp-server` directly in your terminal. On first launch, it fetches the official native C++ release binary for your OS over HTTPS and verifies its SHA-256 digest against `SHA256SUMS.txt` before execution.

## Quick Usage

```bash
# Interactive terminal explorer & operations hub
utp

# Direct HTTPS URL ingestion into cloud storage (zero disk)
utp ingest https://example.com/archive.tar.gz gdrive://Backups/

# Direct cloud-to-cloud streaming transfer
utp transfer gdrive://1BxiMVs0XRA5nF... onedrive://Backups/data.zip

# On-demand zero-disk media streaming (HTTP 206 Range -> VLC / MPV / browser)
utp stream gdrive://movies/clip.mp4 --open

# Start the local utpd REST daemon (bound to 127.0.0.1:8080 by default)
utp daemon start
```

## Security & Privacy

- **Verified Binary Fetch:** Downloads only over HTTPS (with redirect caps), checks SHA-256 in constant time against GitHub Release `SHA256SUMS.txt`, and rejects ZipSlip/TarSlip paths or symlinks.
- **Zero Telemetry & Local Credentials:** OAuth tokens and daemon credentials remain solely in owner-restricted files on your machine.
- **Full Documentation:** [GitHub Repository](https://github.com/ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol) · [Privacy Policy](https://ctp.arpitnayak.tech/privacy)
