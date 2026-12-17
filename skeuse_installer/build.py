# Skeuse Manager - builds the Skeuse (iOS 6.1.4 for iPhone SE) IPSW.
# Everything comes from the Skeuse GitHub release plus the user's own Apple firmware: the release holds the Skeuse tools and an
# overlay (Skeuse's own files and binary patches against iOS 6.1.4 / 10.2.1).
import json
import os
import plistlib
import shutil
import subprocess
import sys
import zipfile

from . import core, toolchain
from .core import Proc, StepError

SKEUSE_REPO = "KiwiOnGit/Skeuse"
RELEASE = "v1.2.8"
RELEASE_URL = os.environ.get("SKEUSE_RELEASE_URL") or f"https://github.com/{SKEUSE_REPO}/releases/download/{RELEASE}/"

R = core.REPO
REL_DIR = os.path.join(core.DATA, "release")
WORK = os.path.join(core.DATA, "work")
KEYS_FILE = os.path.join(R, "docs", "keys_6.1.4_iPhone5,1.txt")
KEYS_FILE_7 = os.path.join(R, "docs", "keys_7.1.2_iPhone5,1.txt")
STOCK_DMG = os.path.join(WORK, "ios6_rootfs_decrypted.dmg")
STOCK_DMG_7 = os.path.join(WORK, "ios7_rootfs_decrypted.dmg")
IOS10_DMG = os.path.join(WORK, "ios10_os.dmg")
MNT6, MNT7, MNT10 = os.path.join(WORK, "mnt_ios6"), os.path.join(WORK, "mnt_ios7"), os.path.join(WORK, "mnt_ios10")
STAGE = os.path.join(WORK, "stage")
STAGE_7 = os.path.join(WORK, "stage_ios7")
KERNEL_IM4P = os.path.join(WORK, "kernelcache.skeuse.n69")
KERNEL_IM4P_U = os.path.join(WORK, "kernelcache.skeuse.n69u")
KERNEL_IM4P_7 = os.path.join(WORK, "kernelcache.skeuse.ios7.n69")
OUT_IPSW = os.path.join(core.IPSW_DIR, "SkeuSE_iPhoneSE_iOS6_14D27.ipsw")
OUT_IPSW_7 = os.path.join(core.IPSW_DIR, "SkeuSE_iPhoneSE_iOS7_14D27.ipsw")
DATA_TAR_7 = os.path.join(WORK, "ios7_data.tar")
BUILD_REV = "4-" + RELEASE
REV_FILE = OUT_IPSW + ".rev"
REV_FILE_7 = OUT_IPSW_7 + ".rev"


def env():
    e = dict(os.environ)
    e["PYTHONPATH"] = core.PYLIB + os.pathsep + e.get("PYTHONPATH", "")
    e["COPYFILE_DISABLE"] = "1"
    return e


PURE = not core.IS_MAC or bool(os.environ.get("SKEUSE_PURE"))   # unpack/write the images in Python (always on Linux)


def can_build():
    """(ok, reason). macOS uses hdiutil/asr; Linux uses the Python HFS tools."""
    if core.IS_WINDOWS:
        return False, "The firmware image builder is supported on macOS and Linux only."
    if not (core.IS_MAC or core.IS_LINUX):
        return False, "Building the iOS 6 image needs macOS or Linux."
    return True, ""


def find_built_ipsw():
    if not (os.path.exists(OUT_IPSW) and os.path.getsize(OUT_IPSW) > 1 << 30):
        return None
    try:
        return OUT_IPSW if open(REV_FILE).read().strip() == BUILD_REV else None
    except OSError:
        return None


def find_built_ipsw_7():
    if not (os.path.exists(OUT_IPSW_7) and os.path.getsize(OUT_IPSW_7) > 1 << 30 and os.path.exists(DATA_TAR_7)):
        return None
    try:
        return OUT_IPSW_7 if open(REV_FILE_7).read().strip() == BUILD_REV else None
    except OSError:
        return None


# ---------------------------------------------------------------- the Skeuse release
def fetch_release(log, progress=None, cancel=None, release=None, release_url=None, ios7=False):
    """Download and verify the tools + overlay + kernel patch of a Skeuse release; unpack the tools into R."""
    rel = release or RELEASE
    url = release_url or (f"https://github.com/{SKEUSE_REPO}/releases/download/{rel}/" if release else RELEASE_URL)
    stamp = os.path.join(R, ".release")
    os.makedirs(REL_DIR, exist_ok=True)
    meta_path = os.path.join(REL_DIR, "release.json")
    log(f"Getting Skeuse {rel} from github.com/{SKEUSE_REPO}...")
    core.download(url + "release.json", meta_path, cancel=cancel)
    meta = json.load(open(meta_path))
    files = {}
    keys = ("tools", "overlay_ios7", "kernel_ios7") if ios7 else ("tools", "overlay", "kernel", "kernel_n69u")
    for key in keys:
        if key not in meta:
            if key == "kernel_n69u":   # older releases only carry the n69 kernel
                continue
            raise StepError(f"Skeuse release {rel} does not include {key}.")
        a = meta[key]
        files[key] = core.download(url + a["name"], os.path.join(REL_DIR, a["name"]), "sha256", a["sha256"], progress, cancel)
    req_key = KEYS_FILE_7 if ios7 else KEYS_FILE
    if not (os.path.exists(stamp) and open(stamp).read().strip() == meta["tools"]["sha256"] and os.path.exists(req_key)):
        shutil.rmtree(R, ignore_errors=True)
        os.makedirs(R)
        core.safe_extract_tar(files["tools"], R)
        open(stamp, "w").write(meta["tools"]["sha256"])
    return files


# ---------------------------------------------------------------- Apple firmware
def _ios10_parts(ipsw10, log):
    """Extract the iOS 10.2.1 root filesystem image and kernelcache from the user's IPSW."""
    with zipfile.ZipFile(ipsw10) as z:
        bm = plistlib.loads(z.read("BuildManifest.plist"))
        os_dmg = bm["BuildIdentities"][0]["Manifest"]["OS"]["Info"]["Path"]
        kcs = {bi["Info"]["DeviceClass"]: bi["Manifest"]["KernelCache"]["Info"]["Path"] for bi in bm["BuildIdentities"]}
        if not os.path.exists(IOS10_DMG):
            log("Unpacking the iOS 10.2.1 system image...")
            with z.open(os_dmg) as src, open(IOS10_DMG + ".tmp", "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 22)
            os.replace(IOS10_DMG + ".tmp", IOS10_DMG)
        kp = {}
        for board, name in (("n69ap", "kernelcache.stock"), ("n69uap", "kernelcache.stock.n69u")):
            if board in kcs:
                kp[board] = os.path.join(WORK, name)
                with open(kp[board], "wb") as f:
                    f.write(z.read(kcs[board]))
    return kp


def _attach(dmg, mnt, owners, log):
    if os.path.isdir(os.path.join(mnt, "System")):
        return
    os.makedirs(mnt, exist_ok=True)
    cmd = ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mnt] + (["-owners", "on"] if owners else []) + [dmg]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise StepError("Could not open the firmware image.\n" + r.stderr[-300:])


def _unpack(dmg, dest, sidecar, log, cancel):
    """Linux: unpack a firmware dmg as the current user. The owners macOS would show go to the sidecar JSON."""
    if os.path.isfile(dest + ".done"):
        return
    shutil.rmtree(dest, ignore_errors=True)
    log("Unpacking " + os.path.basename(dmg) + " ...")
    cmd = [sys.executable, os.path.join(R, "tools", "hfsx.py"), "extract", dmg, dest] + ([sidecar] if sidecar else [])
    p = Proc(cmd, env=env(), on_line=log, cancel=cancel)
    if p.wait(timeout=3600) != 0:
        raise StepError("Could not unpack the firmware image.\n" + "\n".join(p.lines[-4:]))
    open(dest + ".done", "w").close()


def _detach(mnt):
    if os.path.ismount(mnt):
        subprocess.run(["hdiutil", "detach", "-force", mnt], capture_output=True)


def _extract_stock_rootfs(ipsw6, log, keys_file=KEYS_FILE, dest_dmg=STOCK_DMG, label="iOS 6.1.4"):
    """Stock root filesystem from the downloaded IPSW, decrypted with its published key (owners/modes source)."""
    import plistlib
    import re as _re
    import zipfile
    key = _re.search(r"RootFSKey\s*=\s*([0-9a-f]{72})", open(keys_file).read())
    if not key:
        raise StepError(f"The {label} root key is missing from docs/.")
    sys.path.insert(0, core.PYLIB)
    sys.path.insert(0, os.path.join(R, "tools"))
    import vfdecrypt
    with zipfile.ZipFile(ipsw6) as z:
        rp = plistlib.loads(z.read("Restore.plist"))
        name = rp["SystemRestoreImages"]["User"]
        enc = os.path.join(core.DATA, name)
        log(f"Unpacking {name} from the {label} IPSW...")
        with z.open(name) as src, open(enc, "wb") as dst:
            while True:
                b = src.read(1 << 22)
                if not b:
                    break
                dst.write(b)
    os.makedirs(os.path.dirname(dest_dmg), exist_ok=True)
    log(f"Decrypting the {label} root filesystem...")
    vfdecrypt.decrypt_dmg(enc, dest_dmg + ".tmp", key.group(1))
    os.replace(dest_dmg + ".tmp", dest_dmg)
    os.remove(enc)


def _kernel_im4p(delta, kc_stock, dest, log, cancel):
    """Skeuse kernel (AMFI + camera + absinthed AES fix) as the IM4P the IPSW carries."""
    tools = os.path.join(R, "tools")
    body0, extra = os.path.join(WORK, "kernel.stock.raw"), os.path.join(WORK, "kernel.extra")
    raw, body = os.path.join(WORK, "kernel.skeuse.raw"), os.path.join(WORK, "kernel_body.raw")
    try:
        p = Proc([sys.executable, "-m", "pyimg4", "im4p", "extract", "-i", kc_stock, "-o", body0, "--extra", extra], env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=600) != 0:
            raise StepError("Could not read the iOS 10.2.1 kernel.\n" + "\n".join(p.lines[-4:]))
        p = Proc([sys.executable, os.path.join(tools, "overlay.py"), "kernel-apply", "--stock", body0, "--delta", delta, "--out", raw],
                 env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=600) != 0:
            raise StepError("Could not patch the kernel.\n" + "\n".join(p.lines[-4:]))
        data, ex = open(raw, "rb").read(), open(extra, "rb").read()
        if data[-len(ex):] != ex:
            raise StepError("The patched kernel does not end with the expected blob; refusing to pack it.")
        with open(body, "wb") as f:
            f.write(data[:-len(ex)])
        cmd = [sys.executable, "-m", "pyimg4", "im4p", "create", "-i", body, "-o", dest, "-f", "krnl",
               "-d", "KernelCacheBuilder-1162.30.1", "--lzss", "--extra", extra]
        p = Proc(cmd, env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=600) != 0 or not os.path.exists(dest):
            raise StepError("Could not package the kernel.\n" + "\n".join(p.lines[-4:]))
    finally:
        for tmp in (body0, extra, raw, body):
            try:
                os.remove(tmp)
            except OSError:
                pass


def build(ipsw10, ipsw6, log, step, cancel, progress=None):
    ok, why = can_build()
    if not ok:
        raise StepError(why)
    os.makedirs(WORK, exist_ok=True)
    step("Download Skeuse")
    files = fetch_release(log, progress, cancel)
    step("Unpacking iOS 6.1.4")
    if not os.path.exists(STOCK_DMG):
        _extract_stock_rootfs(ipsw6, log)
    kc_stock = _ios10_parts(ipsw10, log)
    stock_owners = os.path.join(WORK, "ios6_owners.json")
    try:
        if not PURE:
            _attach(STOCK_DMG, MNT6, True, log)
            _attach(IOS10_DMG, MNT10, False, log)
        else:
            _unpack(STOCK_DMG, MNT6, stock_owners, log, cancel)
            _unpack(IOS10_DMG, MNT10, None, log, cancel)
        step("Packaging the Skeuse system")
        owners = os.path.join(WORK, "owners.json")
        p = Proc([sys.executable, os.path.join(R, "tools", "overlay.py"), "apply", "--overlay", files["overlay"], "--ios6", MNT6,
                  "--ios10", MNT10, "--stage", STAGE, "--owners", owners], env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=3600) != 0:
            raise StepError("Applying the Skeuse files failed.\n" + "\n".join(p.lines[-4:]))
        p = Proc([sys.executable, os.path.join(R, "tools", "build_flash_image.py"), "--no-jb", "--staging", STAGE, "--owners", owners,
                  "--stock-mount", MNT6] + (["--stock-owners", stock_owners] if PURE else []),
                 cwd=R, env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=3600) != 0:
            raise StepError("Packaging the system files failed.\n" + "\n".join(p.lines[-4:]))
    finally:
        if not PURE:
            _detach(MNT6)
            _detach(MNT10)
        else:
            for d in (MNT6, MNT10):
                shutil.rmtree(d, ignore_errors=True)
                try:
                    os.remove(d + ".done")
                except OSError:
                    pass
    shutil.rmtree(STAGE, ignore_errors=True)
    step("Packaging the kernel (AMFI + camera + sign-in fix)")
    _kernel_im4p(files["kernel"], kc_stock["n69ap"], KERNEL_IM4P, log, cancel)
    extra_args = []
    if "kernel_n69u" in files and "n69uap" in kc_stock:
        _kernel_im4p(files["kernel_n69u"], kc_stock["n69uap"], KERNEL_IM4P_U, log, cancel)
        extra_args = ["--kernel-n69u-im4p", KERNEL_IM4P_U]
    step("Building the iOS 6 disk image (this is the long one)")
    p = Proc([sys.executable, os.path.join(R, "tools", "build_skeuse_ipsw.py"), "--stock-ipsw", ipsw10,
              "--kernel-im4p", KERNEL_IM4P, "--out", OUT_IPSW] + extra_args, cwd=R, env=env(), on_line=log, cancel=cancel)
    if p.wait(timeout=4 * 3600) != 0 or not os.path.exists(OUT_IPSW):
        raise StepError("Building the Skeuse IPSW failed.\n" + "\n".join(p.lines[-4:]))
    open(REV_FILE, "w").write(BUILD_REV)
    try:
        os.remove(os.path.join(R, "work", "flash", "root.tar"))   # data.tar stays: the install rebuilds /var from it
    except OSError:
        pass
    return OUT_IPSW


def build_ios7(ipsw10, ipsw7, log, step, cancel, progress=None):
    ok, why = can_build()
    if not ok:
        raise StepError(why)
    os.makedirs(WORK, exist_ok=True)
    step("Download Skeuse")
    files = fetch_release(log, progress, cancel, ios7=True)
    step("Unpacking iOS 7.1.2")
    if not os.path.exists(STOCK_DMG_7):
        _extract_stock_rootfs(ipsw7, log, keys_file=KEYS_FILE_7, dest_dmg=STOCK_DMG_7, label="iOS 7.1.2")
    kc_stock = _ios10_parts(ipsw10, log)
    stock_owners = os.path.join(WORK, "ios7_owners.json")
    try:
        if not PURE:
            _attach(STOCK_DMG_7, MNT7, True, log)
            _attach(IOS10_DMG, MNT10, False, log)
        else:
            _unpack(STOCK_DMG_7, MNT7, stock_owners, log, cancel)
            _unpack(IOS10_DMG, MNT10, None, log, cancel)
        step("Packaging the Skeuse system")
        owners = os.path.join(WORK, "owners_ios7.json")
        p = Proc([sys.executable, os.path.join(R, "tools", "overlay.py"), "apply", "--overlay", files["overlay_ios7"], "--ios6", MNT7,
                  "--ios10", MNT10, "--stage", STAGE_7, "--owners", owners], env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=3600) != 0:
            raise StepError("Applying the Skeuse iOS 7 files failed.\n" + "\n".join(p.lines[-4:]))
        p = Proc([sys.executable, os.path.join(R, "tools", "build_flash_image.py"), "--no-jb", "--staging", STAGE_7, "--owners", owners,
                  "--stock-mount", MNT7] + (["--stock-owners", stock_owners] if PURE else []),
                 cwd=R, env=env(), on_line=log, cancel=cancel)
        if p.wait(timeout=3600) != 0:
            raise StepError("Packaging the iOS 7 system files failed.\n" + "\n".join(p.lines[-4:]))
        shutil.copyfile(os.path.join(R, "work", "flash", "data.tar"), DATA_TAR_7)
    finally:
        if not PURE:
            _detach(MNT7)
            _detach(MNT10)
        else:
            for d in (MNT7, MNT10):
                shutil.rmtree(d, ignore_errors=True)
                try:
                    os.remove(d + ".done")
                except OSError:
                    pass
    shutil.rmtree(STAGE_7, ignore_errors=True)
    step("Packaging the kernel (AMFI + camera + sign-in fix)")
    _kernel_im4p(files["kernel_ios7"], kc_stock["n69ap"], KERNEL_IM4P_7, log, cancel)
    step("Building the iOS 7 disk image (this is the long one)")
    p = Proc([sys.executable, os.path.join(R, "tools", "build_skeuse_ipsw.py"), "--stock-ipsw", ipsw10,
              "--kernel-im4p", KERNEL_IM4P_7, "--out", OUT_IPSW_7], cwd=R, env=env(), on_line=log, cancel=cancel)
    if p.wait(timeout=4 * 3600) != 0 or not os.path.exists(OUT_IPSW_7):
        raise StepError("Building the Skeuse iOS 7 IPSW failed.\n" + "\n".join(p.lines[-4:]))
    open(REV_FILE_7, "w").write(BUILD_REV)
    try:
        os.remove(os.path.join(R, "work", "flash", "root.tar"))
    except OSError:
        pass
    return OUT_IPSW_7
