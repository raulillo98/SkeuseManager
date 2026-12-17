# Skeuse Manager - fetches everything the app needs, without sudo:
# turdus_merula, the two IPSWs, and a few pure-Python helper libraries.
import glob
import hashlib
import os
import re
import subprocess
import sys

from . import core
from .core import StepError, download

SEP_LOL = "https://sep.lol"

# Verified against api.ipsw.me (sha1, size). Apple still serves both files.
IPSW10 = dict(
    name="iPhoneSE_10.2.1_14D27_Restore.ipsw",
    url="http://appldnld.apple.com/ios10.2.1/031-96769-20170112-61558B4E-D81D-11E6-9610-F301D55B5B9D/iPhoneSE_10.2.1_14D27_Restore.ipsw",
    sha1="a091a70b44f8aeb347408447c15d1718f8c9962a", size=2355627938, label="iOS 10.2.1 for iPhone SE")  # base for the Skeuse build
IPSW1033 = dict(
    name="iPhone_4.0_64bit_10.3.3_14G60_Restore.ipsw",
    url="http://appldnld.apple.com/ios10.3.3/091-23133-20170719-CA8E78E6-6977-11E7-968B-2B9100BA0AE3/iPhone_4.0_64bit_10.3.3_14G60_Restore.ipsw",
    sha1="46067e863e47f93bc867e865063bd8848cd80e9e", size=2541278062, label="iOS 10.3.3 for iPhone SE")  # APFS->HFS bridge before 10.2.1
IPSW15 = dict(
    name="iPhone_4.0_64bit_15.8.8_19H422_Restore.ipsw",
    url="https://updates.cdn-apple.com/2025FallFCS/fullrestores/122-77321/C113B49D-5014-4DEA-9C43-9AA3D772355B/iPhone_4.0_64bit_15.8.8_19H422_Restore.ipsw",
    sha1="cf4309309ba1194915669302db5394c03c635180", size=5229896987, label="iOS 15.8.8 for iPhone SE")
IPSW6 = dict(
    name="iPhone5,1_6.1.4_10B350_Restore.ipsw",
    url="https://secure-appldnld.apple.com/iOS6.1/091-3403.20130502.Xerz1/iPhone5,1_6.1.4_10B350_Restore.ipsw",
    sha1="53b6aa61ee9c258ea66d8c28bb5bfe3fd4ba7939", size=1037550400, label="iOS 6.1.4 (iPhone 5)")
IPSW7 = dict(
    name="iPhone5,1_7.1.2_11D257_Restore.ipsw",
    url="https://secure-appldnld.apple.com/iOS7.1/031-4773.20140627.undN4/iPhone5,1_7.1.2_11D257_Restore.ipsw",
    sha1="bf9be36c5141da03213507d2ca1813421fed83e3", size=1363433485, label="iOS 7.1.2 (iPhone 5)")

PIP_PACKAGES = ["certifi", "zstandard", "paramiko", "pymobiledevice3", "pyimg4", "pycryptodome"]


def ipsw_path(info):
    return os.path.join(core.IPSW_DIR, info["name"])


# ------------------------------------------------------------ python helper libs
def libs_ready():
    return all(os.path.isdir(os.path.join(core.PYLIB, d)) for d in ("paramiko", "pymobiledevice3", "zstandard", "pyimg4"))


def install_libs(log, cancel):
    os.makedirs(core.PYLIB, exist_ok=True)
    py = sys.executable

    def pip_ok():
        return subprocess.run([py, "-m", "pip", "--version"], capture_output=True).returncode == 0

    if not pip_ok():
        log("Setting up pip...")
        subprocess.run([py, "-m", "ensurepip", "--user"], capture_output=True)
        if not pip_ok():
            gp = os.path.join(core.DATA, "get-pip.py")
            download("https://bootstrap.pypa.io/get-pip.py", gp)
            subprocess.run([py, gp, "--user", "--break-system-packages"], capture_output=True)
        if not pip_ok():
            raise StepError("Python's package installer (pip) is not available and could not be set up.")
    # An old system pip can't match wheels on newer macOS and falls back to compiling; use a fresh one.
    newpip = os.path.join(core.DATA, "newpip")
    env = dict(os.environ, PYTHONPATH=newpip)
    base = [py, "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    core.Proc(base + ["--upgrade", "--target", newpip, "pip"], on_line=lambda s: None, cancel=cancel).wait(timeout=300)
    if not os.path.isdir(os.path.join(newpip, "pip")):
        env = None
    for pkg in PIP_PACKAGES:
        log(f"Installing helper library: {pkg}")
        for extra in (["--only-binary=:all:"], []):
            p = core.Proc(base + ["--upgrade", "--target", core.PYLIB] + extra + [pkg], env=env,
                          on_line=lambda s: None, cancel=cancel)
            rc = p.wait(timeout=900)
            if rc == 0:
                break
        if rc != 0:
            raise StepError(f"Could not install helper library '{pkg}'.\n" + "\n".join(p.lines[-6:]))
    if core.PYLIB not in sys.path:
        sys.path.insert(0, core.PYLIB)


# ------------------------------------------------------------ turdus_merula
def _platform_key():
    if core.IS_MAC:
        return "macosx.tar.gz"
    if core.IS_LINUX:
        return f"linux-{core.machine()}.tar.gz"
    if core.IS_WINDOWS:
        raise StepError("turdus_merula does not publish a supported Windows build. Use macOS or Linux for phone operations.")
    raise StepError("Skeuse Manager supports macOS and Linux only.")


def turdus_dir():
    """Folder holding bin/turdus_merula and bin/turdusra1n, or None."""
    for p in glob.glob(os.path.join(core.TOOLS_DIR, "*", "bin", "turdusra1n")):
        d = os.path.dirname(os.path.dirname(p))
        if os.access(os.path.join(d, "bin", "turdus_merula"), os.X_OK):
            return d
    return None


def install_turdus(progress, cancel):
    if turdus_dir():
        return turdus_dir()
    key = _platform_key()
    page = core.http_get(SEP_LOL).decode("utf-8", "replace")
    # Download links carry the file's SHA-384 as a path segment: /files/releases/<ver>/<sha384>/<file>
    m = re.search(r'href="(/files/releases/[^"/]+/([0-9a-f]{96})/(turdus_m3rula_[^"/]*' + re.escape(key) + r'))"', page)
    if not m:
        raise StepError("Could not find the turdus_merula download for this computer on sep.lol.")
    url, sha384, fname = SEP_LOL + m.group(1), m.group(2), m.group(3)
    dest = os.path.join(core.TOOLS_DIR, fname)
    download(url, dest, "sha384", sha384, progress, cancel)
    dst = os.path.join(core.TOOLS_DIR, "turdus_merula")
    os.makedirs(dst, exist_ok=True)
    core.safe_extract_tar(dest, dst)
    d = turdus_dir()
    if not d:
        raise StepError("turdus_merula downloaded but its programs were not found inside.")
    for b in os.listdir(os.path.join(d, "bin")):
        os.chmod(os.path.join(d, "bin", b), 0o755)
    return d


# ------------------------------------------------------------ firmware
def ensure_ipsw(info, progress, cancel):
    p = ipsw_path(info)
    if os.path.exists(p) and os.path.getsize(p) == info["size"]:
        return p  # verified when downloaded; size check is enough on later runs
    download(info["url"], p, "sha1", info["sha1"], progress, cancel)
    return p


# ------------------------------------------------------------ kpf_noop (Skeuse's kernel is already patched)
KPF_SHA384 = "168cb0e99d8684abe7a30e05a9fc9e27096e622fd0238f07f592fd86e21e147c6af997596eeea2a0d41bfb6b67bfdb80"
KPF_CMD, KPF_PROLOGUE, RET = 0x7134, bytes.fromhex("ff4304d1"), bytes.fromhex("c0035fd6")


def make_kpf_noop(turdus):
    """Derive kpf_noop.bin from the user's own turdusra1n."""
    out = os.path.join(core.DATA, "kpf_noop.bin")
    if os.path.exists(out):
        return out
    import zstandard
    data = open(os.path.join(turdus, "bin", "turdusra1n"), "rb").read()
    for m in re.finditer(re.escape(b"\x28\xb5\x2f\xfd"), data):
        try:
            raw = zstandard.ZstdDecompressor().decompressobj().decompress(data[m.start():m.start() + 40000])
        except Exception:
            continue
        if hashlib.sha384(raw).hexdigest() == KPF_SHA384:
            a = bytearray(raw)
            if a[KPF_CMD:KPF_CMD + 4] != KPF_PROLOGUE:
                break
            a[KPF_CMD:KPF_CMD + 4] = RET
            with open(out, "wb") as f:
                f.write(a)
            return out
    raise StepError("This turdus_merula build is not the one Skeuse was tested with (kernel patch module not found).")
