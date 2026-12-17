import io
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skeuse_installer import core, updater  # noqa: E402


class WindowsPathTests(unittest.TestCase):
    def test_windows_data_directory_uses_local_app_data_without_elevation(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse Local Data ") as temp:
            local = os.path.join(temp, "Perfil", "AppData", "Local")
            with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.dict(
                os.environ, {"LOCALAPPDATA": local}, clear=False
            ):
                os.environ.pop("SKEUSE_DATA_DIR", None)
                path = core._data_dir()
            self.assertEqual(path, os.path.join(local, "Skeuse Manager"))
            probe = os.path.join(path, "write-check.txt")
            Path(probe).write_text("ok", encoding="utf-8")
            self.assertEqual(Path(probe).read_text(encoding="utf-8"), "ok")

    def test_configured_data_directory_supports_unicode_and_spaces(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse data ") as temp:
            path = os.path.join(temp, "Datos del usuario", "iPhone")
            with mock.patch.dict(os.environ, {"SKEUSE_DATA_DIR": path}, clear=False):
                result = core._data_dir()
            self.assertEqual(result, os.path.abspath(path))
            self.assertTrue(os.path.isdir(result))

    def test_tar_extracts_relative_files_under_a_spaced_path(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse extraction ") as temp:
            destination = os.path.join(temp, "carpeta ñ con espacios")
            bundle = io.BytesIO()
            with tarfile.open(fileobj=bundle, mode="w") as archive:
                data = b"isolated test data"
                member = tarfile.TarInfo("folder ñ/file with spaces.txt")
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
            with tarfile.open(fileobj=io.BytesIO(bundle.getvalue()), mode="r:") as archive:
                core.safe_extract_tar_obj(archive, destination)
            found = Path(destination, "folder ñ", "file with spaces.txt")
            self.assertEqual(found.read_bytes(), b"isolated test data")

    def test_tar_rejects_traversal_and_absolute_windows_paths(self):
        names = ["../escape.txt"]
        if os.name == "nt":
            names.extend([r"..\..\escape.txt", r"C:\outside.txt", r"\\server\share\outside.txt"])
        for name in names:
            bundle = io.BytesIO()
            with tarfile.open(fileobj=bundle, mode="w") as archive:
                member = tarfile.TarInfo(name)
                member.size = 1
                archive.addfile(member, io.BytesIO(b"x"))
            with tempfile.TemporaryDirectory(prefix="Skeuse safe extract ") as temp:
                with tarfile.open(fileobj=io.BytesIO(bundle.getvalue()), mode="r:") as archive:
                    with self.assertRaises(core.StepError, msg=name):
                        core.safe_extract_tar_obj(archive, os.path.join(temp, "out"))


class ProcessTests(unittest.TestCase):
    def test_process_receives_arguments_with_spaces_without_a_shell(self):
        value = "path with spaces & shell characters"
        lines = []
        proc = core.Proc([sys.executable, "-c", "import sys; print(sys.argv[1])", value], on_line=lines.append)
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertEqual(lines, [value])

    def test_cancel_stops_a_child_process(self):
        cancel = threading.Event()
        proc = core.Proc([sys.executable, "-c", "import time; time.sleep(30)"], cancel=cancel)
        timer = threading.Timer(0.25, cancel.set)
        timer.start()
        try:
            with self.assertRaises(core.Cancelled):
                proc.wait(timeout=10)
            self.assertIsNotNone(proc.p.poll())
        finally:
            timer.cancel()
            if proc.p.poll() is None:
                proc.kill()

    def test_download_writes_verified_file_to_a_unicode_windows_path(self):
        payload = b"download fixture"

        class Response(io.BytesIO):
            status = 200
            headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        with tempfile.TemporaryDirectory(prefix="Skeuse downloads ") as temp:
            destination = os.path.join(temp, "Descargas ñ", "firmware file.ipsw")
            digest = hashlib.sha256(payload).hexdigest()
            with mock.patch.object(core.urllib.request, "urlopen", return_value=Response(payload)):
                result = core.download("https://example.invalid/fixture", destination, "sha256", digest)
            self.assertEqual(result, destination)
            self.assertEqual(Path(destination).read_bytes(), payload)
            self.assertFalse(os.path.exists(destination + ".part"))

    def test_windows_phone_flow_guard_is_clear(self):
        with mock.patch.object(core, "IS_WINDOWS", True):
            with self.assertRaisesRegex(core.StepError, "tethered-boot operations need a host toolchain that is unavailable"):
                core.require_tethered_usb_support()

    def test_windows_updater_does_not_apply_the_macos_linux_tarball(self):
        with mock.patch.object(core, "IS_WINDOWS", True):
            self.assertIsNone(updater.check())
            self.assertIsNone(updater.check_skeuse())
            with self.assertRaisesRegex(core.StepError, "Windows source ZIP"):
                updater.apply({})


class StartupTests(unittest.TestCase):
    def test_offline_startup_check_creates_data_path_and_does_not_open_a_phone(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse startup check ") as temp:
            data = os.path.join(temp, "Datos", "App con espacios")
            env = dict(os.environ, SKEUSE_DATA_DIR=data)
            result = subprocess.run(
                [sys.executable, str(ROOT / "skeuse_installer.py"), "--check"],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Skeuse Manager startup OK", result.stdout)
            self.assertIn(data, result.stdout)
            self.assertTrue(os.path.isdir(data))

    def test_native_windows_build_command_fails_before_downloads(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse build guard ") as temp:
            data = os.path.join(temp, "Datos", "App con espacios")
            env = dict(os.environ, SKEUSE_DATA_DIR=data)
            result = subprocess.run(
                [sys.executable, str(ROOT / "skeuse_installer.py"), "--build-only"],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("supported on macOS and Linux only", result.stderr)
            self.assertEqual(set(os.listdir(data)), {"ipsw", "turdus", "activation", "logs"})

    def test_windows_package_contains_launchers_and_keeps_macos_bundle_out(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse package ") as temp:
            archive_path = os.path.join(temp, "paquete con espacios.zip")
            result = subprocess.run(
                [sys.executable, str(ROOT / "make_windows_release.py"), "--output", archive_path],
                cwd=str(ROOT), capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with zipfile.ZipFile(archive_path) as archive:
                self.assertIsNone(archive.testzip())
                names = archive.namelist()
                self.assertIn("launch_windows.bat", names)
                self.assertIn("launch_windows.ps1", names)
                self.assertIn("skeuse_installer/core.py", names)
                self.assertIn("LICENSE", names)
                self.assertFalse(any(name.startswith("Skeuse Manager.app/") for name in names))
                launch = archive.getinfo("launch.sh")
                self.assertTrue((launch.external_attr >> 16) & 0o111)

    @unittest.skipUnless(os.name == "nt", "PowerShell launcher integration check runs on Windows")
    def test_powershell_launcher_forwards_startup_check(self):
        powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        if not powershell:
            self.skipTest("PowerShell executable is not on PATH")
        with tempfile.TemporaryDirectory(prefix="Skeuse PowerShell ") as temp:
            data = os.path.join(temp, "Datos", "App con espacios")
            env = dict(os.environ, SKEUSE_DATA_DIR=data)
            result = subprocess.run(
                [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ROOT / "launch_windows.ps1"), "--check"],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=45,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Skeuse Manager startup OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
