import base64
import io
import hashlib
import os
from pathlib import Path
import runpy
import shlex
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
from skeuse_installer import core, updater, wsl_bridge  # noqa: E402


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

    def test_wsl_does_not_try_to_open_a_polkit_password_prompt(self):
        from skeuse_installer import restore
        with mock.patch.object(core, "IS_WSL", True), mock.patch.object(core, "which") as which:
            self.assertFalse(restore.install_udev_rule())
        which.assert_not_called()
        self.assertIn("sudo tee /etc/udev/rules.d/39-skeuse-apple-dfu.rules", restore.udev_rule_instructions())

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
                self.assertIn("skeuse_installer/wsl_bridge.py", names)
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

    @unittest.skipUnless(os.name == "nt", "Windows WSL command routing check runs on Windows")
    def test_wsl_command_starts_the_bridge_without_opening_native_gui(self):
        script = runpy.run_path(str(ROOT / "skeuse_installer.py"), run_name="skeuse_manager_test")
        old_argv = sys.argv
        try:
            sys.argv = [str(ROOT / "skeuse_installer.py"), "--wsl"]
            with mock.patch.object(wsl_bridge, "launch") as launch:
                self.assertEqual(script["main"](), 0)
            launch.assert_called_once_with()
        finally:
            sys.argv = old_argv


class WslLauncherTests(unittest.TestCase):
    def test_wsl_sync_script_quotes_paths_with_spaces_and_apostrophes(self):
        linux_source = "/mnt/c/Users/Alex O'Neil/Skeuse Manager/source"
        script = wsl_bridge._sync_script(linux_source)
        self.assertEqual(script.splitlines()[0], "source_dir=" + shlex.quote(linux_source))
        self.assertIn('mkdir -pv -- "$project_dir"', script)

    def test_wsl_bootstrap_base64_preserves_the_exact_script(self):
        linux_source = "/mnt/c/Users/Alex O'Neil/Skeuse Manager/source"
        bootstrap = wsl_bridge._sync_bootstrap(linux_source)
        encoded = bootstrap.removeprefix("printf %s ").removesuffix(" | base64 -d | bash -s")
        self.assertTrue(encoded)
        self.assertEqual(base64.b64decode(encoded).decode("utf-8"), wsl_bridge._sync_script(linux_source))

    def test_wsl_button_uses_a_direct_dialog_instead_of_waiting_on_the_ui_queue(self):
        from skeuse_installer import gui

        class FakeThread:
            def __init__(self, target, daemon):
                self.target = target
                self.daemon = daemon
                self.started = False

            def start(self):
                self.started = True

        app = type("FakeApp", (), {})()
        app._dialog = mock.Mock(return_value=True)
        app.confirm = mock.Mock(side_effect=AssertionError("confirm() would block Tk's UI thread"))
        app.wsl_btn = mock.Mock()
        app.sub_lbl = mock.Mock()
        app._post = mock.Mock()
        app.flog = mock.Mock()
        threads = []

        def make_thread(target, daemon):
            thread = FakeThread(target, daemon)
            threads.append(thread)
            return thread

        with mock.patch.object(gui.threading, "Thread", side_effect=make_thread):
            gui.App._launch_wsl_mode(app)

        app._dialog.assert_called_once()
        self.assertEqual(app._dialog.call_args.args[0], "Start the Linux version in WSL2?")
        app.confirm.assert_not_called()
        app.wsl_btn.config.assert_called_once_with(state="disabled")
        app.sub_lbl.config.assert_called_once_with(text="Checking WSL2 and preparing the Linux copy…")
        self.assertEqual(len(threads), 1)
        self.assertTrue(threads[0].started)

    def test_wsl_usb_permission_error_shows_manual_steps_and_stops_retry_loop(self):
        from skeuse_installer import stages

        class FakeUI:
            def __init__(self):
                self.messages = []

            def say(self, title, text):
                self.messages.append((title, text))

        ui = FakeUI()
        with mock.patch.object(core, "IS_WSL", True):
            with self.assertRaises(core.Cancelled):
                stages._handle_usb_permission(ui)
        self.assertEqual(ui.messages[0][0], "Configure WSL USB permissions")
        self.assertIn("sudo udevadm trigger", ui.messages[0][1])

    def test_decodes_utf16_wsl_distribution_list(self):
        self.assertEqual(wsl_bridge._decode_cli("Ubuntu\r\nDebian\r\n".encode("utf-16le")), "Ubuntu\r\nDebian\r\n")

    def test_staged_copy_omits_git_user_data_and_build_outputs(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse WSL stage ") as temp:
            source = Path(temp, "source")
            source.mkdir()
            (source / "launch.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            for folder in (".git", "data", "dist", "work", "Skeuse Manager.app", "skeuse_installer"):
                (source / folder).mkdir()
                (source / folder / "marker.txt").write_text(folder, encoding="utf-8")
            (source / "skeuse_installer" / "app.py").write_text("print('ok')", encoding="utf-8")
            destination = Path(temp, "staged")
            wsl_bridge._stage_project(str(source), str(destination))
            self.assertTrue((destination / "launch.sh").is_file())
            self.assertTrue((destination / "skeuse_installer" / "app.py").is_file())
            for folder in (".git", "data", "dist", "work", "Skeuse Manager.app"):
                self.assertFalse((destination / folder).exists())

    @unittest.skipUnless(os.name == "nt", "WSL launch simulation runs on Windows")
    def test_wsl_launch_quotes_spaced_path_in_the_shell_script(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse Project ") as temp:
            source = Path(temp, "Manager Source")
            source.mkdir()
            (source / "launch.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            linux_source = "/mnt/c/Temp/Skeuse Manager WSL/source"
            calls = [
                subprocess.CompletedProcess([], 0, "Ubuntu\r\n".encode("utf-16le"), b""),
                subprocess.CompletedProcess([], 0, b"KERNEL=5.15.0-microsoft-standard-WSL2\nDISPLAY=:0\nWAYLAND_DISPLAY=wayland-0\n", b""),
                subprocess.CompletedProcess([], 0, (linux_source + "\n").encode(), b""),
                subprocess.CompletedProcess([], 0, b"SKEUSE_WSL_READY\n", b""),
            ]
            with mock.patch.object(wsl_bridge.core, "APP_DIR", str(source)), \
                 mock.patch.object(wsl_bridge.shutil, "which", return_value="wsl.exe"), \
                 mock.patch.object(wsl_bridge.subprocess, "run", side_effect=calls) as run, \
                 mock.patch.object(wsl_bridge.subprocess, "Popen") as popen:
                wsl_bridge.launch()

            self.assertEqual(run.call_count, 4)
            sync_command = run.call_args_list[3].args[0]
            bootstrap = sync_command[sync_command.index("-c") + 1]
            encoded = bootstrap.removeprefix("printf %s ").removesuffix(" | base64 -d | bash -s")
            sync_script = base64.b64decode(encoded).decode("utf-8")
            self.assertEqual(len(sync_command), 7)
            self.assertEqual(sync_script.splitlines()[0], "source_dir=" + shlex.quote(linux_source))
            self.assertIn('mkdir -pv -- "$project_dir"', sync_script)
            self.assertIn("cp -a -- \"$source_dir\"/.", sync_script)
            self.assertEqual(popen.call_args.args[0][-3:], ["bash", "-lc", wsl_bridge._LAUNCH_LINUX_APP])

    @unittest.skipUnless(os.name == "nt", "WSL launch simulation runs on Windows")
    def test_missing_ubuntu_tools_shows_install_command_and_does_not_launch(self):
        with tempfile.TemporaryDirectory(prefix="Skeuse WSL missing tools ") as temp:
            source = Path(temp, "source")
            source.mkdir()
            (source / "launch.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            results = [
                subprocess.CompletedProcess([], 0, "Ubuntu\r\n".encode("utf-16le"), b""),
                subprocess.CompletedProcess([], 0, b"KERNEL=5.15.0-microsoft-standard-WSL2\nDISPLAY=:0\n", b""),
                subprocess.CompletedProcess([], 0, b"/mnt/c/Skeuse/source\n", b""),
                subprocess.CompletedProcess([], 20, b"Run in Ubuntu: sudo apt update && sudo apt install -y python3-tk usbmuxd\n", b""),
            ]
            with mock.patch.object(wsl_bridge.core, "APP_DIR", str(source)), \
                 mock.patch.object(wsl_bridge.shutil, "which", return_value="wsl.exe"), \
                 mock.patch.object(wsl_bridge.subprocess, "run", side_effect=results), \
                 mock.patch.object(wsl_bridge.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(core.StepError, "sudo apt update"):
                    wsl_bridge.launch()
            popen.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "WSL launch simulation runs on Windows")
    def test_wsl1_is_rejected_before_copy_or_launch(self):
        results = [
            subprocess.CompletedProcess([], 0, "Ubuntu\r\n".encode("utf-16le"), b""),
            subprocess.CompletedProcess([], 0, b"KERNEL=5.10.16.3-microsoft-standard\nDISPLAY=:0\n", b""),
        ]
        with mock.patch.object(wsl_bridge.shutil, "which", return_value="wsl.exe"), \
             mock.patch.object(wsl_bridge.subprocess, "run", side_effect=results), \
             mock.patch.object(wsl_bridge.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(core.StepError, "not running on WSL2"):
                wsl_bridge.launch()
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
