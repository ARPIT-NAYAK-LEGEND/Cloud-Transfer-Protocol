"""Console-script wrappers forwarding commands to native UTP / UTPD binaries."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Optional

from .installer import BinaryVerificationError, UnsupportedPlatformError, ensure_binary


def _run_binary(base_names: list[str], label: str, argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    exe_names = [f"{n}.exe" for n in base_names] if os.name == "nt" else base_names

    try:
        binary_path = ensure_binary(exe_names)
    except (UnsupportedPlatformError, BinaryVerificationError, OSError) as exc:
        print(f"[{label} Error] {exc}", file=sys.stderr)
        return 1

    if os.name == "nt":
        try:
            proc = subprocess.run([str(binary_path), *args], shell=False)
            if proc.returncode in (-1073741515, 0xC0000135):
                print(
                    f"[{label} Error] Native executable {binary_path} failed to load a Windows DLL "
                    f"(0xC0000135). Clear %LOCALAPPDATA%\\utp\\bin or reinstall the full release bundle.",
                    file=sys.stderr,
                )
            return proc.returncode
        except KeyboardInterrupt:
            return 130
        except OSError as exc:
            print(f"[{label} Error] Failed to execute {binary_path}: {exc}", file=sys.stderr)
            return 1

    os.execv(str(binary_path), [str(binary_path), *args])
    return 0


def main_utp() -> None:
    raise SystemExit(_run_binary(["utp"], "UTP"))


def main_utpd() -> None:
    raise SystemExit(_run_binary(["utpd", "utp-server"], "UTPD"))
