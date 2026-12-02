import hashlib
import io
import os
import stat
import struct
import sys
import tarfile
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

PYPI_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PYPI_ROOT))

from utp_engine import cli, installer  # noqa: E402


def _build_minimal_pe_with_imports(dll_names: list[str]) -> bytes:
    """Builds a minimal valid PE32+ image whose Import Directory lists dll_names."""
    import_rva = 0x1000
    file_offset = 0x200
    n_entries = len(dll_names)
    desc_bytes_len = (n_entries + 1) * 20
    str_offset = desc_bytes_len

    strings = bytearray()
    name_rvas: list[int] = []
    for name in dll_names:
        name_rvas.append(import_rva + str_offset + len(strings))
        strings.extend(name.encode("ascii") + b"\x00")

    descs = bytearray()
    for name_rva in name_rvas:
        descs.extend(struct.pack("<IIIII", 0, 0, 0, name_rva, 0))
    descs.extend(b"\x00" * 20)

    rdata = bytes(descs) + bytes(strings)
    buf = bytearray(file_offset + len(rdata))
    buf[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off : pe_off + 4] = b"PE\x00\x00"
    n_sec = 1
    opt_sz = 240  # PE32+ optional header (112 bytes + 16*8 data directories)
    struct.pack_into("<H", buf, pe_off + 6, n_sec)
    struct.pack_into("<H", buf, pe_off + 20, opt_sz)

    opt_off = pe_off + 24
    struct.pack_into("<H", buf, opt_off, 0x20B)  # PE32+
    struct.pack_into("<I", buf, opt_off + 108, 16)  # NumberOfRvaAndSizes
    dir_base = opt_off + 112
    struct.pack_into("<II", buf, dir_base + 8, import_rva, len(descs))

    sec_off = opt_off + opt_sz
    struct.pack_into("<8sIIII", buf, sec_off, b".rdata\x00\x00", len(rdata), import_rva, len(rdata), file_offset)
    buf[file_offset : file_offset + len(rdata)] = rdata
    return bytes(buf)


class TestUtpEngineInstaller(unittest.TestCase):
    def test_get_asset_name_supported_and_rejected(self) -> None:
        self.assertEqual(installer.get_asset_name("Windows", "AMD64"), "utp-windows-x64.zip")
        self.assertEqual(installer.get_asset_name("Linux", "x86_64"), "utp-linux-x64.tar.gz")
        self.assertEqual(installer.get_asset_name("Darwin", "arm64"), "utp-macos.tar.gz")
        with self.assertRaises(installer.UnsupportedPlatformError):
            installer.get_asset_name("Linux", "aarch64")
        with self.assertRaises(installer.UnsupportedPlatformError):
            installer.get_asset_name("FreeBSD", "amd64")

    def test_parse_sha256sums_handles_prefixes_and_invalid_entries(self) -> None:
        valid_hex = "a" * 64
        other_hex = "b" * 64
        sums = (
            f"{valid_hex}  utp-windows-x64/utp-windows-x64.zip\n"
            f"{other_hex.upper()} *utp-linux-x64.tar.gz\n"
            "not-a-hash utp-macos.tar.gz\n"
        )
        self.assertEqual(installer.parse_sha256sums(sums, "utp-windows-x64.zip"), valid_hex)
        self.assertEqual(installer.parse_sha256sums(sums, "utp-linux-x64.tar.gz"), other_hex)
        self.assertIsNone(installer.parse_sha256sums(sums, "utp-macos.tar.gz"))

    def test_verify_sha256_match_mismatch_and_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "archive.zip"
            payload = b"verified-utp-binary-payload"
            p.write_bytes(payload)
            good = hashlib.sha256(payload).hexdigest()
            self.assertTrue(installer.verify_sha256(p, good))
            self.assertFalse(installer.verify_sha256(p, "0" * 64))
            self.assertFalse(installer.verify_sha256(p, "short"))

            empty = Path(tmp) / "empty.zip"
            empty.write_bytes(b"")
            self.assertFalse(installer.verify_sha256(empty, hashlib.sha256(b"").hexdigest()))

    def test_download_https_only_and_redirect_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out.bin"
            with self.assertRaises(installer.BinaryVerificationError):
                installer.download_https_file("http://example.com/utp.tar.gz", dest)

            handler = installer._HttpsOnlyRedirectHandler(max_redirects=2)
            req = urllib.request.Request("https://github.com/org/repo/file.zip")
            with self.assertRaises(installer.BinaryVerificationError):
                handler.redirect_request(req, None, 302, "Found", {}, "http://downgraded.example/file.zip")

            r1 = handler.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/a")
            r2 = handler.redirect_request(r1, None, 302, "Found", {}, "https://objects.githubusercontent.com/b")
            with self.assertRaises(installer.BinaryVerificationError):
                handler.redirect_request(r2, None, 302, "Found", {}, "https://objects.githubusercontent.com/c")

    def test_safe_extract_zip_blocks_zipslip_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache = tmp_dir / "cache"

            # Valid extraction + ignored non-binary docs + path-traversal ignored/rejected
            zpath = tmp_dir / "good.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("utp.exe", b"MZ" + b"\x00" * 64)
                zf.writestr("README.md", b"docs")
                zf.writestr("../../evil/utpd.exe", b"MZ" + b"\x00" * 32)
            extracted = installer.safe_extract_binaries(zpath, cache, {"utp.exe", "utpd.exe"})
            self.assertEqual([p.name for p in extracted], ["utp.exe"])
            self.assertFalse((tmp_dir / "evil").exists())

            # Zip symlink must fail closed
            zsym = tmp_dir / "sym.zip"
            with zipfile.ZipFile(zsym, "w") as zf:
                zi = zipfile.ZipInfo("utp.exe")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, b"/etc/passwd")
            with self.assertRaises(installer.BinaryVerificationError):
                installer.safe_extract_binaries(zsym, cache, {"utp.exe"})

    def test_safe_extract_tar_blocks_tarslip_and_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache = tmp_dir / "cache"

            tpath = tmp_dir / "good.tar.gz"
            with tarfile.open(tpath, "w:gz") as tf:
                data = b"\x7fELF" + b"\x00" * 64
                ti = tarfile.TarInfo("utp")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))

                evil = tarfile.TarInfo("../escape/utpd")
                evil.size = len(data)
                tf.addfile(evil, io.BytesIO(data))

            extracted = installer.safe_extract_binaries(tpath, cache, {"utp", "utpd"})
            self.assertEqual([p.name for p in extracted], ["utp"])
            self.assertFalse((tmp_dir / "escape").exists())

            tsym = tmp_dir / "sym.tar.gz"
            with tarfile.open(tsym, "w:gz") as tf:
                sym = tarfile.TarInfo("utp")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/bin/sh"
                tf.addfile(sym)
            with self.assertRaises(installer.BinaryVerificationError):
                installer.safe_extract_binaries(tsym, cache, {"utp"})

    def test_is_native_executable_and_resolve_binary_rejects_shims(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            shim = tmp_dir / "utp"
            shim.write_bytes(b"#!/usr/bin/env python3\nprint('loop')\n")
            self.assertFalse(installer.is_native_executable(shim, is_windows=False))

            elf = tmp_dir / "utp_elf"
            elf.write_bytes(b"\x7fELF\x02\x01\x01\x00")
            self.assertTrue(installer.is_native_executable(elf, is_windows=False))

            pe = tmp_dir / "utp.exe"
            pe.write_bytes(b"MZ\x90\x00")
            self.assertTrue(installer.is_native_executable(pe, is_windows=True))
            self.assertFalse(installer.is_native_executable(shim, is_windows=True))

            # Cache resolution finds valid native executable and avoids downloading
            cache = tmp_dir / "cache"
            cache.mkdir()
            isolated_pkg_dir = tmp_dir / "site-packages" / "utp_engine"
            isolated_pkg_dir.mkdir(parents=True)
            cached_bin = cache / ("utp.exe" if os.name == "nt" else "utp")
            cached_bin.write_bytes(b"MZ\x90\x00" if os.name == "nt" else b"\x7fELF\x02\x01")
            resolved = installer.resolve_binary(
                [cached_bin.name],
                cache_dir=cache,
                package_dir=isolated_pkg_dir,
                search_path=False,
            )
            self.assertEqual(resolved, cached_bin)

            # Monorepo root checkout discovery works when CMakeLists.txt is present 2 levels up
            mock_repo = tmp_dir / "mock_repo"
            mock_pkg = mock_repo / "pypi" / "utp_engine"
            mock_pkg.mkdir(parents=True)
            (mock_repo / "CMakeLists.txt").write_text("project(utp)\n", encoding="utf-8")
            repo_bin = mock_repo / cached_bin.name
            repo_bin.write_bytes(b"MZ\x90\x00" if os.name == "nt" else b"\x7fELF\x02\x01")
            resolved_repo = installer.resolve_binary(
                [cached_bin.name],
                cache_dir=cache,
                package_dir=mock_pkg,
                search_path=False,
            )
            self.assertEqual(resolved_repo, repo_bin)

    def test_safe_extract_windows_companion_dlls_and_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache = tmp_dir / "cache"
            zpath = tmp_dir / "win_bundle.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("utp.exe", b"MZ" + b"\x00" * 64)
                zf.writestr("libcurl-4.dll", b"MZ" + b"\x00" * 32)
                zf.writestr("libstdc++-6.dll", b"MZ" + b"\x00" * 32)
                zf.writestr("../../evil/injected.dll", b"MZ" + b"\x00" * 16)
                zf.writestr("README.md", b"ignored")

            extracted = installer.safe_extract_binaries(zpath, cache, {"utp.exe", "utpd.exe"})
            self.assertEqual(
                sorted(p.name for p in extracted),
                ["libcurl-4.dll", "libstdc++-6.dll", "utp.exe"],
            )
            self.assertFalse((tmp_dir / "evil").exists())

            # Unix tarball must NOT extract arbitrary .dll files
            tpath = tmp_dir / "linux_bundle.tar.gz"
            with tarfile.open(tpath, "w:gz") as tf:
                for fname, payload in [("utp", b"\x7fELF\x00\x00"), ("evil.dll", b"MZ\x00\x00")]:
                    ti = tarfile.TarInfo(fname)
                    ti.size = len(payload)
                    tf.addfile(ti, io.BytesIO(payload))
            unix_cache = tmp_dir / "unix_cache"
            extracted_unix = installer.safe_extract_binaries(tpath, unix_cache, {"utp", "utpd"})
            self.assertEqual([p.name for p in extracted_unix], ["utp"])
            self.assertFalse((unix_cache / "evil.dll").exists())

    def test_read_pe_imports_and_find_missing_windows_dlls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bin_dir = tmp_dir / "bin"
            sys_dir = tmp_dir / "sys"
            bin_dir.mkdir()
            sys_dir.mkdir()

            (sys_dir / "KERNEL32.dll").write_bytes(b"MZ" + b"\x00" * 64)
            exe_path = bin_dir / "utp.exe"
            exe_path.write_bytes(
                _build_minimal_pe_with_imports(
                    ["KERNEL32.dll", "api-ms-win-crt-runtime-l1-1-0.dll", "libcurl-4.dll"]
                )
            )
            self.assertEqual(
                installer.read_pe_imports(exe_path),
                ["KERNEL32.dll", "api-ms-win-crt-runtime-l1-1-0.dll", "libcurl-4.dll"],
            )
            self.assertEqual(
                installer.find_missing_windows_dlls(exe_path, search_dirs=[sys_dir]),
                ["libcurl-4.dll"],
            )

            # Once companion DLL is placed next to executable (with transitive dep), all resolve
            (bin_dir / "libcurl-4.dll").write_bytes(_build_minimal_pe_with_imports(["zlib1.dll"]))
            self.assertEqual(
                installer.find_missing_windows_dlls(exe_path, search_dirs=[sys_dir]),
                ["zlib1.dll"],
            )
            (bin_dir / "zlib1.dll").write_bytes(_build_minimal_pe_with_imports([]))
            self.assertEqual(
                installer.find_missing_windows_dlls(exe_path, search_dirs=[sys_dir]),
                [],
            )

            # bundle_windows_runtime_dlls recursively gathers non-system DLLs into dest_dir
            toolchain_dir = tmp_dir / "ucrt64_bin"
            toolchain_dir.mkdir()
            (toolchain_dir / "libcurl-4.dll").write_bytes(_build_minimal_pe_with_imports(["zlib1.dll"]))
            (toolchain_dir / "zlib1.dll").write_bytes(_build_minimal_pe_with_imports([]))
            bundled_dest = tmp_dir / "bundled_dest"
            copied = installer.bundle_windows_runtime_dlls(
                [exe_path], toolchain_dir, bundled_dest, system_dirs=[sys_dir]
            )
            self.assertEqual(copied, ["libcurl-4.dll", "zlib1.dll"])
            self.assertTrue((bundled_dest / "libcurl-4.dll").is_file())
            self.assertTrue((bundled_dest / "zlib1.dll").is_file())

    def test_ensure_binary_refreshes_cache_when_windows_dll_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache = tmp_dir / "cache"
            cache.mkdir()
            pkg_dir = tmp_dir / "site-packages" / "utp_engine"
            pkg_dir.mkdir(parents=True)
            cached_exe = cache / "utp.exe"
            cached_exe.write_bytes(_build_minimal_pe_with_imports(["libcurl-4.dll"]))

            if os.name == "nt":
                def fake_install(**_kwargs):
                    (cache / "libcurl-4.dll").write_bytes(_build_minimal_pe_with_imports([]))
                    return [cached_exe, cache / "libcurl-4.dll"]

                with mock.patch("utp_engine.installer.find_missing_windows_dlls", side_effect=[["libcurl-4.dll"], []]):
                    with mock.patch("utp_engine.installer.install_release_binaries", side_effect=fake_install) as minstall:
                        resolved = installer.ensure_binary(["utp.exe"], cache_dir=cache, package_dir=pkg_dir)
                        self.assertEqual(resolved, cached_exe)
                        minstall.assert_called_once()

                with mock.patch("utp_engine.installer.find_missing_windows_dlls", return_value=["libcurl-4.dll"]):
                    with mock.patch("utp_engine.installer.install_release_binaries", side_effect=fake_install):
                        with self.assertRaises(installer.BinaryVerificationError):
                            installer.ensure_binary(["utp.exe"], cache_dir=cache, package_dir=pkg_dir)

    def test_cli_forwards_arguments_without_shell(self) -> None:
        fake_bin = Path("C:/fake/utp.exe" if os.name == "nt" else "/tmp/utp")
        with mock.patch("utp_engine.cli.ensure_binary", return_value=fake_bin):
            if os.name == "nt":
                completed = mock.Mock(returncode=0)
                with mock.patch("subprocess.run", return_value=completed) as mrun:
                    rc = cli._run_binary(["utp"], "UTP", ["--help"])
                    self.assertEqual(rc, 0)
                    mrun.assert_called_once_with([str(fake_bin), "--help"], shell=False)

                dll_fail = mock.Mock(returncode=-1073741515)
                with mock.patch("subprocess.run", return_value=dll_fail), mock.patch("sys.stderr", new=io.StringIO()) as err:
                    rc = cli._run_binary(["utp"], "UTP", ["--help"])
                    self.assertEqual(rc, -1073741515)
                    self.assertIn("0xC0000135", err.getvalue())
            else:
                with mock.patch("os.execv") as mexec:
                    cli._run_binary(["utp"], "UTP", ["--help"])
                    mexec.assert_called_once_with(str(fake_bin), [str(fake_bin), "--help"])


if __name__ == "__main__":
    unittest.main()
