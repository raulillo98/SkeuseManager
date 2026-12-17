# Skeuse Manager - core helpers: folders, downloads, USB detection, process runner.
# Pure standard library so the app starts on a machine with nothing installed.
import hashlib
import json
import os
import platform
import re
import select
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
IS_WSL = IS_LINUX and (
    bool(os.environ.get("WSL_DISTRO_NAME"))
    or "microsoft" in platform.release().casefold()
)


def _data_dir():
    configured = os.environ.get("SKEUSE_DATA_DIR")
    if configured:
        d = os.path.abspath(os.path.expanduser(configured))
    elif IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        d = os.path.join(local, "Skeuse Manager")
    else:
        d = os.path.join(APP_DIR, "data")
    try:
        os.makedirs(d, exist_ok=True)
        t = os.path.join(d, ".w")
        open(t, "w").close()
        os.remove(t)
        return d
    except OSError:  # read-only install (e.g. mounted image): keep data in the user's home
        d = os.path.join(os.path.expanduser("~"), ".skeuse-installer")
        os.makedirs(d, exist_ok=True)
        return d


DATA = _data_dir()
# The Skeuse source tree: downloaded from the Skeuse GitHub release by build.fetch_release (SKEUSE_REPO overrides it).
REPO = os.environ.get("SKEUSE_REPO") or os.path.join(DATA, "skeuse")
IPSW_DIR = os.path.join(DATA, "ipsw")
TOOLS_DIR = os.path.join(DATA, "turdus")
RECORDS_DIR = os.path.join(DATA, "activation")
LOG_DIR = os.path.join(DATA, "logs")
PYLIB = os.path.join(DATA, "pylib-%d.%d" % sys.version_info[:2])
for _d in (IPSW_DIR, TOOLS_DIR, RECORDS_DIR, LOG_DIR):
    os.makedirs(_d, exist_ok=True)
if os.path.isdir(PYLIB) and PYLIB not in sys.path:
    sys.path.insert(0, PYLIB)

class Cancelled(Exception):
    pass


class StepError(Exception):
    """A failure with a message that is safe to show a non-technical user."""


WINDOWS_USB_LIMIT = (
    "Native Windows can open the Skeuse Manager interface. iPhone DFU restore and tethered-boot operations need a host toolchain that is unavailable on Windows. "
    "The required turdus_merula and Legacy iOS Kit flows do not provide a supported native Windows build. "
    "Use macOS or Linux for phone operations. The README describes an experimental WSL2/USB-IP option; "
    "it is not verified for this device or restore flow."
)


def require_tethered_usb_support():
    if IS_WINDOWS:
        raise StepError(WINDOWS_USB_LIMIT)


# ---------------------------------------------------------------- state
class State:
    """Small JSON file so a closed app resumes where it stopped."""

    def __init__(self, path=os.path.join(DATA, "state.json")):
        self.path = path
        self.d = {}
        try:
            with open(path) as f:
                self.d = json.load(f)
        except (OSError, ValueError):
            pass

    def get(self, k, default=None):
        return self.d.get(k, default)

    def set(self, k, v):
        self.d[k] = v
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.d, f, indent=1)
        os.replace(tmp, self.path)


# ---------------------------------------------------------------- downloads
def ssl_context():
    try:
        import certifi  # present once the helper libraries are installed
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "SkeuseManager/1.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
        return r.read()


def hash_file(path, algo, progress=None, cancel=None):
    h = hashlib.new(algo)
    size = os.path.getsize(path)
    done = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            if cancel and cancel.is_set():
                raise Cancelled()
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, size)
    return h.hexdigest()


def download(url, dest, algo=None, digest=None, progress=None, cancel=None, retries=6):
    """Resumable download to dest. progress(done, total, bytes_per_sec). Verifies digest if given."""
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    if os.path.exists(dest) and digest:
        if hash_file(dest, algo, cancel=cancel) == digest:
            return dest
        os.remove(dest)
    part = dest + ".part"
    last_err = None
    for attempt in range(retries):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        req = urllib.request.Request(url, headers={"User-Agent": "SkeuseManager/1.0"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        try:
            with urllib.request.urlopen(req, timeout=30, context=ssl_context()) as r:
                if have and r.status != 206:  # server ignored Range
                    have = 0
                total = have + int(r.headers.get("Content-Length") or 0)
                mode = "ab" if have else "wb"
                t0, b0 = time.time(), have
                with open(part, mode) as f:
                    while True:
                        if cancel and cancel.is_set():
                            raise Cancelled()
                        chunk = r.read(1 << 18)
                        if not chunk:
                            break
                        f.write(chunk)
                        have += len(chunk)
                        if progress:
                            dt = max(time.time() - t0, 0.001)
                            progress(have, total, (have - b0) / dt)
            break
        except Cancelled:
            raise
        except Exception as e:  # network blip: wait and resume
            last_err = e
            time.sleep(min(2 * (attempt + 1), 10))
    else:
        raise StepError(f"Download failed ({last_err}). Check your internet connection and try again.")
    if digest:
        got = hash_file(part, algo, cancel=cancel)
        if got != digest:
            os.remove(part)
            raise StepError("The downloaded file is corrupt (checksum mismatch). Please try again.")
    os.replace(part, dest)
    return dest


def safe_extract_tar_obj(t, dest):
    os.makedirs(dest, exist_ok=True)
    base = os.path.realpath(os.path.abspath(dest))

    def inside(path):
        try:
            return os.path.normcase(os.path.commonpath((base, path))) == os.path.normcase(base)
        except ValueError:  # different Windows drives or malformed UNC path
            return False

    for m in t.getmembers():
        drive, _ = os.path.splitdrive(m.name)
        if drive or os.path.isabs(m.name) or m.name.startswith(("/", "\\\\")):
            raise StepError("Archive contains an unsafe path.")
        member_path = m.name.replace("\\", os.sep) if IS_WINDOWS else m.name
        tgt = os.path.realpath(os.path.join(base, member_path))
        if not inside(tgt):
            raise StepError("Archive contains an unsafe path.")
        if m.issym():
            link = os.path.realpath(os.path.join(os.path.dirname(tgt), m.linkname))
            if not inside(link):
                raise StepError("Archive contains an unsafe link.")
        elif m.islnk():
            link_path = m.linkname.replace("\\", os.sep) if IS_WINDOWS else m.linkname
            link = os.path.realpath(os.path.join(base, link_path))
            if not inside(link):
                raise StepError("Archive contains an unsafe link.")
        if m.isdev():
            raise StepError("Archive contains a device file.")
    t.extractall(dest)


def safe_extract_tar(path, dest):
    with tarfile.open(path) as t:
        safe_extract_tar_obj(t, dest)


# ---------------------------------------------------------------- USB
APPLE_VID = 0x05AC
PID_DFU, PID_RECOVERY = 0x1227, 0x1281


def apple_usb_devices():
    """[(pid, serial)] for every Apple USB device. No root, no libraries."""
    out = []
    if IS_LINUX:
        base = "/sys/bus/usb/devices"
        try:
            names = os.listdir(base)
        except OSError:
            return out
        for n in names:
            p = os.path.join(base, n)
            try:
                vid = int(open(os.path.join(p, "idVendor")).read().strip(), 16)
                if vid != APPLE_VID:
                    continue
                pid = int(open(os.path.join(p, "idProduct")).read().strip(), 16)
                try:
                    ser = open(os.path.join(p, "serial")).read().strip()
                except OSError:
                    ser = ""
                out.append((pid, ser))
            except (OSError, ValueError):
                continue
    elif IS_MAC:
        try:
            txt = subprocess.run(["ioreg", "-p", "IOUSB", "-l", "-w0"], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return out
        for blk in re.split(r"\+-o ", txt)[1:]:
            v = re.search(r'"idVendor" = (\d+)', blk)
            p = re.search(r'"idProduct" = (\d+)', blk)
            if not (v and p) or int(v.group(1)) != APPLE_VID:
                continue
            s = re.search(r'"USB Serial Number" = "([^"]*)"', blk)
            out.append((int(p.group(1)), s.group(1) if s else ""))
    return out


def device_mode():
    """'dfu' | 'pwned-dfu' | 'recovery' | 'normal' | None"""
    mode = None
    for pid, ser in apple_usb_devices():
        if pid == PID_DFU:
            return "pwned-dfu" if "PWND" in ser else "dfu"
        if pid == PID_RECOVERY:
            mode = "recovery"
        elif mode is None and 0x1290 <= pid <= 0x12AF:  # iPhone/iPad in normal mode
            mode = "normal"
    return mode


def normal_ios_version():
    """ProductVersion of an iPhone8,4 running normally, else None."""
    code = "import sys;from pymobiledevice3.__main__ import main;sys.argv=['x','usbmux','list'];main()"
    try:
        out = subprocess.run([sys.executable, "-I", "-c", "import sys;sys.path.insert(0,%r);%s" % (PYLIB, code)],
                             capture_output=True, text=True, timeout=30).stdout
        for d in json.loads(out[out.index("["):]):
            if d.get("ProductType") == "iPhone8,4":
                return d.get("ProductVersion")
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- processes
class Proc:
    """Run a command with live output and cancellation on POSIX and Windows."""

    def __init__(self, cmd, cwd=None, env=None, on_line=None, cancel=None):
        self.cmd, self.on_line, self.cancel = cmd, on_line, cancel
        self.lines = []
        self.windows = os.name == "nt"
        if self.windows:
            self.p = subprocess.Popen(
                cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, bufsize=0, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
            self.m = None
        else:
            import pty
            m, s = pty.openpty()
            self.p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=s, stdout=s, stderr=s,
                                      start_new_session=True, close_fds=True)
            os.close(s)
            self.m = m

    def send(self, text):
        data = text.encode()
        if self.windows:
            if self.p.stdin is None or self.p.poll() is not None:
                return
            try:
                self.p.stdin.write(data)
                self.p.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
        else:
            os.write(self.m, data)

    def wait(self, timeout=None, watch=None, prompt_cb=None):
        """Pump output until exit. watch(line) may call self.send()."""
        if self.windows:
            return self._wait_windows(timeout, watch, prompt_cb)
        buf = b""
        t0 = time.time()
        seen, idle = None, time.time()
        try:
            while True:
                if self.cancel and self.cancel.is_set():
                    self.kill()
                    raise Cancelled()
                if timeout and time.time() - t0 > timeout:
                    self.kill()
                    raise StepError("A tool took too long and was stopped.")
                r, _, _ = select.select([self.m], [], [], 0.2)
                if r:
                    try:
                        data = os.read(self.m, 65536)
                    except OSError:
                        data = b""
                    if not data:
                        if self.p.poll() is not None:
                            break
                        time.sleep(0.05)
                        continue
                    buf += data
                    parts = re.split(rb"[\r\n]+", buf)
                    buf = parts.pop()
                    for ln in parts:
                        self._line(ln, watch)
                elif self.p.poll() is not None:
                    break
                if prompt_cb and buf.strip():  # a prompt has no newline: act when output goes quiet
                    if buf != seen:
                        seen, idle = buf, time.time()
                    elif time.time() - idle > 1.2:
                        prompt_cb(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", buf.decode("utf-8", "replace")).strip())
                        buf, seen = b"", None
            if buf.strip():
                self._line(buf, watch)
            return self.p.wait()
        finally:
            try:
                os.close(self.m)
            except OSError:
                pass

    def _wait_windows(self, timeout, watch, prompt_cb):
        """Read redirected pipes on a helper thread; select() does not support Windows pipes."""
        import queue
        import threading

        output = queue.Queue()
        ended = object()

        def reader():
            try:
                while True:
                    chunk = self.p.stdout.read(4096)
                    if not chunk:
                        break
                    output.put(chunk)
            except OSError:
                pass
            finally:
                output.put(ended)

        threading.Thread(target=reader, daemon=True).start()
        buf = b""
        t0 = time.time()
        seen, idle = None, time.time()
        stream_ended = False
        try:
            while True:
                if self.cancel and self.cancel.is_set():
                    self.kill()
                    raise Cancelled()
                if timeout and time.time() - t0 > timeout:
                    self.kill()
                    raise StepError("A tool took too long and was stopped.")
                try:
                    chunk = output.get(timeout=0.2)
                except queue.Empty:
                    chunk = None
                if chunk is ended:
                    stream_ended = True
                elif chunk:
                    buf += chunk
                    parts = re.split(rb"[\r\n]+", buf)
                    buf = parts.pop()
                    for line in parts:
                        self._line(line, watch)
                if prompt_cb and buf.strip():
                    if buf != seen:
                        seen, idle = buf, time.time()
                    elif time.time() - idle > 1.2:
                        prompt_cb(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", buf.decode("utf-8", "replace")).strip())
                        buf, seen = b"", None
                if stream_ended and self.p.poll() is not None:
                    break
            if buf.strip():
                self._line(buf, watch)
            return self.p.wait()
        finally:
            for stream in (self.p.stdin, self.p.stdout):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _line(self, raw, watch):
        s = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw.decode("utf-8", "replace")).strip()
        if not s:
            return
        self.lines.append(s)
        if self.on_line:
            self.on_line(s)
        if watch:
            watch(s)

    def kill(self):
        import signal
        if self.windows:
            if self.p.poll() is not None:
                return
            try:
                self.p.send_signal(signal.CTRL_BREAK_EVENT)
                self.p.wait(timeout=0.5)
                return
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
            try:
                self.p.terminate()
                self.p.wait(timeout=0.5)
                return
            except (OSError, subprocess.TimeoutExpired):
                pass
            try:
                subprocess.run(["taskkill.exe", "/PID", str(self.p.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
            if self.p.poll() is None:
                try:
                    self.p.kill()
                except OSError:
                    pass
            return
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
            time.sleep(0.5)
            if self.p.poll() is None:
                os.killpg(self.p.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass


def which(name, extra=()):
    for d in list(extra) + os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def machine():
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "amd64" if m in ("x86_64", "amd64") else m
