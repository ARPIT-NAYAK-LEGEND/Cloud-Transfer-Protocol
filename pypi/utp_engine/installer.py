"""Verified native binary discovery and SHA-256 download installer for UTP."""

from __future__ import annotations

import hashlib
import hmac
import os
import platform
import re
import shutil
import ssl
import stat
import struct
import sys
import sysconfig
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

VERSION = "v2.6.3"
REPO = "ARPIT-NAYAK-LEGEND/Cloud-Transfer-Protocol"
MAX_REDIRECTS = 5
REQUEST_TIMEOUT_SEC = 30
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024  # 100 MiB ceiling

ALLOWED_UNIX_BINARIES = frozenset({"utp", "utpd", "utp-server"})
ALLOWED_WINDOWS_BINARIES = frozenset({"utp.exe", "utpd.exe", "utp-server.exe"})
_WINDOWS_DLL_RE = re.compile(r"^[A-Za-z0-9_.+-]+\.dll$", re.IGNORECASE)
_APISET_PREFIXES = ("api-ms-win-", "ext-ms-win-")

_MACHO_MAGICS = (
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)


class UnsupportedPlatformError(RuntimeError):
    """Raised when prebuilt binaries are unavailable for the host OS/architecture."""


class BinaryVerificationError(RuntimeError):
    """Raised when binary download, TLS, redirect, or SHA-256 verification fails."""


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforces HTTPS-only redirect targets and caps redirect hops."""

    def __init__(self, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self.max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        count = getattr(req, "_utp_redirect_count", 0) + 1
        if count > self.max_redirects:
            raise BinaryVerificationError(f"Exceeded maximum redirects ({self.max_redirects})")

        resolved = urllib.parse.urljoin(req.full_url, newurl)
        parsed = urllib.parse.urlsplit(resolved)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            raise BinaryVerificationError(f"Refusing insecure non-HTTPS redirect target: {parsed.scheme!r}")

        next_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if next_req is not None:
            next_req._utp_redirect_count = count
        return next_req


def get_asset_name(system_name: Optional[str] = None, machine: Optional[str] = None) -> str:
    sys_name = (system_name or platform.system()).lower()
    arch = (machine or platform.machine()).lower()

    if sys_name == "windows":
        if arch in ("amd64", "x86_64", "x64"):
            return "utp-windows-x64.zip"
        raise UnsupportedPlatformError(
            f"Unsupported Windows architecture '{arch}' for prebuilt binaries. Build from source with CMake."
        )
    if sys_name == "linux":
        if arch in ("x86_64", "amd64"):
            return "utp-linux-x64.tar.gz"
        raise UnsupportedPlatformError(
            f"Architecture '{arch}' does not have prebuilt Linux binaries yet. Clone and run ./build.sh."
        )
    if sys_name == "darwin":
        return "utp-macos.tar.gz"

    raise UnsupportedPlatformError(
        f"Unsupported OS '{sys_name}'. Please build from source: https://github.com/{REPO}"
    )


def get_cache_dir(version: str = VERSION) -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "utp" / "bin" / version


def download_https_file(
    url: str,
    dest: Path,
    *,
    timeout: int = REQUEST_TIMEOUT_SEC,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise BinaryVerificationError(f"Refusing non-HTTPS URL: {url}")

    ssl_ctx = ssl.create_default_context()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_ctx),
        _HttpsOnlyRedirectHandler(max_redirects=max_redirects),
    )
    req = urllib.request.Request(url, headers={"User-Agent": f"utp-engine-pypi/{VERSION}"})

    total = 0
    tmp_dest = dest.with_suffix(dest.suffix + ".part")
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise BinaryVerificationError(f"HTTP {status} while fetching {url}")

            final_scheme = urllib.parse.urlsplit(resp.geturl()).scheme.lower()
            if final_scheme != "https":
                raise BinaryVerificationError(f"Refusing insecure final scheme: {final_scheme}")

            with open(tmp_dest, "wb") as out_f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise BinaryVerificationError(f"Download exceeded {max_bytes} byte limit")
                    out_f.write(chunk)
        os.replace(tmp_dest, dest)
    except Exception:
        try:
            tmp_dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def parse_sha256sums(sums_text: str, asset_name: str) -> Optional[str]:
    for raw_line in sums_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^([a-fA-F0-9]{64})\s+\*?(.+)$", line)
        if not match:
            continue
        candidate_name = PurePosixPath(match.group(2).strip().replace("\\", "/")).name
        if candidate_name == asset_name:
            return match.group(1).lower()
    return None


def verify_sha256(file_path: Path, expected_hex: str) -> bool:
    if not file_path.is_file() or file_path.stat().st_size == 0:
        return False
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_hex or ""):
        return False

    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    actual_hex = digest.hexdigest().lower()
    return hmac.compare_digest(actual_hex, expected_hex.lower())


def _safe_member_basename(
    raw_name: str,
    expected_names: Iterable[str],
    *,
    allow_windows_dlls: bool = False,
) -> Optional[str]:
    norm = raw_name.replace("\\", "/")
    if not norm or norm.startswith("/"):
        return None
    if len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
        return None
    parts = PurePosixPath(norm).parts
    if any(part in ("..", "") for part in parts):
        return None
    base = parts[-1]
    if base in expected_names:
        return base
    if allow_windows_dlls and _WINDOWS_DLL_RE.fullmatch(base):
        return base
    return None


def _write_archive_stream(src, out_path: Path, base_name: str) -> Path:
    tmp_out = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        with open(tmp_out, "wb") as dst:
            while True:
                buf = src.read(65536)
                if not buf:
                    break
                dst.write(buf)
        if tmp_out.stat().st_size == 0:
            raise BinaryVerificationError(f"Refusing empty extracted file: {base_name}")
        os.replace(tmp_out, out_path)
    except Exception:
        tmp_out.unlink(missing_ok=True)
        raise
    if os.name != "nt" and not base_name.lower().endswith(".dll"):
        os.chmod(out_path, 0o755)
    return out_path


def safe_extract_binaries(
    archive_path: Path,
    dest_dir: Path,
    expected_names: set[str],
    *,
    allow_windows_dlls: Optional[bool] = None,
) -> list[Path]:
    """Extracts allowlisted executables (and Windows runtime DLLs) without ZipSlip, TarSlip, or symlinks."""
    if allow_windows_dlls is None:
        allow_windows_dlls = any(name.lower().endswith(".exe") for name in expected_names)

    dest_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(dest_dir, 0o700)
        except OSError:
            pass

    extracted: list[Path] = []
    dest_resolved = dest_dir.resolve()

    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                unix_mode = info.external_attr >> 16
                if stat.S_ISLNK(unix_mode):
                    raise BinaryVerificationError(f"Refusing symlink archive entry: {info.filename}")
                base = _safe_member_basename(
                    info.filename, expected_names, allow_windows_dlls=allow_windows_dlls
                )
                if not base:
                    continue
                out_path = (dest_dir / base).resolve()
                if not out_path.is_relative_to(dest_resolved):
                    raise BinaryVerificationError(f"Archive path escape detected: {info.filename}")
                with zf.open(info, "r") as src:
                    extracted.append(_write_archive_stream(src, out_path, base))
    else:
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                if member.isdir():
                    continue
                if member.issym() or member.islnk() or not member.isreg():
                    if _safe_member_basename(
                        member.name, expected_names, allow_windows_dlls=allow_windows_dlls
                    ):
                        raise BinaryVerificationError(f"Refusing non-regular archive entry: {member.name}")
                    continue
                base = _safe_member_basename(
                    member.name, expected_names, allow_windows_dlls=allow_windows_dlls
                )
                if not base:
                    continue
                out_path = (dest_dir / base).resolve()
                if not out_path.is_relative_to(dest_resolved):
                    raise BinaryVerificationError(f"Archive path escape detected: {member.name}")
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src:
                    extracted.append(_write_archive_stream(src, out_path, base))

    return extracted


def read_pe_imports(pe_path: Path) -> list[str]:
    """Reads direct and delay-load PE DLL imports; returns [] for stubs or non-PE files."""
    try:
        data = pe_path.read_bytes()
    except OSError:
        return []
    if len(data) < 0x40 or data[:2] != b"MZ":
        return []
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if pe + 24 > len(data) or data[pe : pe + 4] != b"PE\x00\x00":
        return []

    n_sec = struct.unpack_from("<H", data, pe + 6)[0]
    opt_sz = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    if opt + 2 > len(data) or opt + opt_sz > len(data):
        return []
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic not in (0x10B, 0x20B):
        return []

    is_pe32_plus = magic == 0x20B
    num_dirs_off = opt + (108 if is_pe32_plus else 92)
    dir_base = opt + (112 if is_pe32_plus else 96)
    sec_off = opt + opt_sz
    if num_dirs_off + 4 > len(data) or sec_off + n_sec * 40 > len(data):
        return []

    num_dirs = struct.unpack_from("<I", data, num_dirs_off)[0]
    secs = []
    for i in range(n_sec):
        _, vsz, va, rsz, ra = struct.unpack_from("<8sIIII", data, sec_off + i * 40)
        secs.append((va, max(vsz, rsz), ra))

    def rva2off(rva: int) -> Optional[int]:
        for va, sz, ra in secs:
            if va <= rva < va + sz:
                return ra + (rva - va)
        return None

    def read_cstr(off: int) -> str:
        end = data.find(b"\x00", off)
        return "" if end == -1 else data[off:end].decode("ascii", "replace")

    dlls: list[str] = []
    if num_dirs > 1 and dir_base + 16 <= sec_off:
        imp_rva, imp_sz = struct.unpack_from("<II", data, dir_base + 8)
        off = rva2off(imp_rva) if imp_rva and imp_sz else None
        while off is not None and off + 20 <= len(data):
            _, _, _, name_rva, _ = struct.unpack_from("<IIIII", data, off)
            if not name_rva:
                break
            no = rva2off(name_rva)
            if no is not None:
                name = read_cstr(no)
                if name:
                    dlls.append(name)
            off += 20

    if num_dirs > 13 and dir_base + 112 <= sec_off:
        d_rva, d_sz = struct.unpack_from("<II", data, dir_base + 13 * 8)
        off = rva2off(d_rva) if d_rva and d_sz else None
        while off is not None and off + 32 <= len(data):
            attrs, dll_name, _, _, _, _, _, _ = struct.unpack_from("<IIIIIIII", data, off)
            if not dll_name:
                break
            if attrs & 1:
                no = rva2off(dll_name)
                if no is not None:
                    name = read_cstr(no)
                    if name:
                        dlls.append(name)
            off += 32

    return dlls


def _default_windows_dll_dirs() -> list[Path]:
    win_root = Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows")
    dirs = [win_root / "System32", win_root / "SysWOW64", win_root]
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if raw_dir:
            dirs.append(Path(raw_dir))
    return dirs


def find_missing_windows_dlls(
    exe_path: Path,
    *,
    search_dirs: Optional[list[Path]] = None,
) -> list[str]:
    """Finds non-API-set Windows DLL imports of exe_path that cannot be resolved locally."""
    probe_dirs = [exe_path.parent]
    if search_dirs is None:
        probe_dirs.extend(_default_windows_dll_dirs())
    else:
        probe_dirs.extend(search_dirs)

    dir_indexes: list[dict[str, Path]] = []
    for d in probe_dirs:
        try:
            if d.is_dir():
                dir_indexes.append({p.name.lower(): p for p in d.iterdir() if p.is_file()})
        except OSError:
            continue

    queue = [exe_path]
    seen: set[str] = set()
    missing: list[str] = []

    while queue:
        cur = queue.pop(0)
        for dll in read_pe_imports(cur):
            key = dll.lower()
            if key in seen or key.startswith(_APISET_PREFIXES):
                continue
            seen.add(key)
            found_dll: Optional[Path] = None
            for idx in dir_indexes:
                if key in idx:
                    found_dll = idx[key]
                    break
            if found_dll is None:
                missing.append(dll)
            elif found_dll.parent == exe_path.parent:
                queue.append(found_dll)

    return sorted(missing)


def bundle_windows_runtime_dlls(
    executables: list[Path],
    toolchain_bin_dir: Path,
    dest_dir: Path,
    *,
    system_dirs: Optional[list[Path]] = None,
    require_non_empty: bool = True,
) -> list[str]:
    """Recursively copies non-system Windows PE DLL dependencies into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    toolchain_map = {p.name.lower(): p for p in toolchain_bin_dir.glob("*.dll") if p.is_file()}

    if system_dirs is None:
        win_root = Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows")
        sys_dirs = [win_root / "System32", win_root / "SysWOW64", win_root]
    else:
        sys_dirs = list(system_dirs)

    sys_names: set[str] = set()
    for d in sys_dirs:
        try:
            if d.is_dir():
                sys_names.update(p.name.lower() for p in d.iterdir() if p.is_file())
        except OSError:
            continue

    queue = list(executables)
    seen: set[str] = set()
    copied: list[str] = []

    while queue:
        cur = queue.pop(0)
        for dll in read_pe_imports(cur):
            key = dll.lower()
            if key in seen or key.startswith(_APISET_PREFIXES):
                continue
            seen.add(key)
            src = toolchain_map.get(key)
            if src is not None:
                dst = dest_dir / src.name
                shutil.copy2(src, dst)
                copied.append(src.name)
                queue.append(dst)
            elif key not in sys_names:
                raise BinaryVerificationError(f"Unresolved non-system DLL required by {cur.name}: {dll}")

    if require_non_empty and not copied:
        raise BinaryVerificationError(f"Expected runtime DLL dependencies in {toolchain_bin_dir}, found 0")

    return sorted(copied)


def is_native_executable(path: Path, is_windows: Optional[bool] = None) -> bool:
    if is_windows is None:
        is_windows = os.name == "nt"
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size < 4:
            return False
        with open(path, "rb") as f:
            magic = f.read(4)
    except OSError:
        return False

    if is_windows:
        return magic[:2] == b"MZ"

    # Reject script shims (#! ...) to prevent recursive wrapper self-invocation
    if magic[:2] == b"#!":
        return False
    return magic == b"\x7fELF" or magic in _MACHO_MAGICS


def _excluded_script_dirs() -> set[Path]:
    dirs: set[Path] = set()
    scripts_path = sysconfig.get_path("scripts")
    if scripts_path:
        try:
            dirs.add(Path(scripts_path).resolve())
        except OSError:
            pass
    if sys.argv and sys.argv[0]:
        try:
            dirs.add(Path(sys.argv[0]).resolve().parent)
        except OSError:
            pass
    return dirs


def resolve_binary(
    names: list[str],
    *,
    cache_dir: Optional[Path] = None,
    package_dir: Optional[Path] = None,
    search_path: bool = True,
    is_windows: Optional[bool] = None,
) -> Optional[Path]:
    if is_windows is None:
        is_windows = os.name == "nt"

    pkg_root = (package_dir or Path(__file__).resolve().parent).parent
    pkg_bin = (package_dir or Path(__file__).resolve().parent) / "bin"
    candidate_dirs: list[Path] = [pkg_bin, pkg_root]

    # Monorepo checkout detection (pypi/utp_engine -> repo root is 2 levels up)
    monorepo_root = pkg_root.parent
    if (monorepo_root / "CMakeLists.txt").is_file():
        candidate_dirs.append(monorepo_root)

    candidate_dirs.append(cache_dir or get_cache_dir())

    for directory in candidate_dirs:
        for name in names:
            candidate = directory / name
            if is_native_executable(candidate, is_windows=is_windows):
                return candidate

    if not search_path:
        return None

    excluded_dirs = _excluded_script_dirs()
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_dir:
            continue
        try:
            dir_path = Path(raw_dir).resolve()
        except OSError:
            continue
        if dir_path in excluded_dirs:
            continue
        for name in names:
            candidate = dir_path / name
            if is_native_executable(candidate, is_windows=is_windows):
                return candidate

    return None


def install_release_binaries(
    *,
    version: str = VERSION,
    repo: str = REPO,
    cache_dir: Optional[Path] = None,
    system_name: Optional[str] = None,
    machine: Optional[str] = None,
) -> list[Path]:
    asset_name = get_asset_name(system_name=system_name, machine=machine)
    target_cache = cache_dir or get_cache_dir(version=version)
    is_win = (system_name or platform.system()).lower() == "windows"
    expected_names = set(ALLOWED_WINDOWS_BINARIES if is_win else ALLOWED_UNIX_BINARIES)

    base_url = f"https://github.com/{repo}/releases/download/{version}"
    archive_url = f"{base_url}/{asset_name}"
    checksum_url = f"{base_url}/SHA256SUMS.txt"

    with tempfile.TemporaryDirectory(prefix="utp-install-") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        archive_file = tmp_dir / asset_name
        sums_file = tmp_dir / "SHA256SUMS.txt"

        download_https_file(archive_url, archive_file)
        download_https_file(checksum_url, sums_file)

        expected_sha = parse_sha256sums(sums_file.read_text(encoding="utf-8", errors="replace"), asset_name)
        if not expected_sha:
            raise BinaryVerificationError(f"Checksum for {asset_name} not found in SHA256SUMS.txt")

        if not verify_sha256(archive_file, expected_sha):
            raise BinaryVerificationError(f"SHA-256 checksum verification failed for {asset_name}")

        extracted = safe_extract_binaries(
            archive_file, target_cache, expected_names, allow_windows_dlls=is_win
        )
        if not any(p.name in expected_names for p in extracted):
            raise BinaryVerificationError(f"No valid binaries found inside {asset_name}")
        return extracted


def _is_within_dir(path: Path, parent: Path) -> bool:
    try:
        return path.resolve().is_relative_to(parent.resolve())
    except OSError:
        return False


def ensure_binary(
    names: list[str],
    *,
    cache_dir: Optional[Path] = None,
    package_dir: Optional[Path] = None,
    version: str = VERSION,
    repo: str = REPO,
) -> Path:
    target_cache = cache_dir or get_cache_dir(version=version)
    found = resolve_binary(names, cache_dir=target_cache, package_dir=package_dir)
    if found is not None:
        if os.name == "nt":
            missing = find_missing_windows_dlls(found)
            if not missing:
                return found
            if not _is_within_dir(found, target_cache):
                raise BinaryVerificationError(
                    f"Resolved binary {found} is missing Windows runtime DLLs: {', '.join(missing)}"
                )
            print(
                f"[utp-engine] Cached binary {found.name} is missing runtime DLLs ({', '.join(missing)}); refreshing...",
                file=sys.stderr,
                flush=True,
            )
        else:
            return found

    print(
        f"[utp-engine] Downloading verified UTP {version} native engine from GitHub Releases...",
        file=sys.stderr,
        flush=True,
    )
    install_release_binaries(version=version, repo=repo, cache_dir=target_cache)
    found = resolve_binary(names, cache_dir=target_cache, package_dir=package_dir)
    if found is None:
        raise BinaryVerificationError(f"Native binary {names[0]} unavailable after installation")
    if os.name == "nt":
        missing = find_missing_windows_dlls(found)
        if missing:
            raise BinaryVerificationError(
                f"Missing Windows runtime DLLs for {found.name}: {', '.join(missing)}"
            )
    return found
