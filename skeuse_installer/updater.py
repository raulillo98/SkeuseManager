# Skeuse Manager - updates from the GitHub release of the Manager itself.
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from . import core
from .core import StepError

VERSION = "1.1.34"
REPO = "KiwiOnGit/SkeuseManager"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
SKEUSE_REPO = "KiwiOnGit/Skeuse"
SKEUSE_API = f"https://api.github.com/repos/{SKEUSE_REPO}/releases/latest"
ASSET = "skeuse-manager.tar.gz"
last_error = None  # why the last check() could not reach GitHub
last_skeuse_error = None
KEEP = ("data",)   # user files that an update never touches


def _vt(v):
    out = []
    for p in v.lstrip("vV").split("."):
        n = "".join(ch for ch in p if ch.isdigit())
        out.append(int(n) if n else 0)
    return tuple(out)


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "SkeuseManager/" + VERSION, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=core.ssl_context()) as r:
            return r.read()
    except Exception:
        if not shutil.which("curl"):  # python without root certs: let curl use the system's
            raise
        return subprocess.run(["curl", "-fsSL", "--max-time", str(timeout), "-H", "Accept: application/vnd.github+json", url],
                              check=True, capture_output=True).stdout


def check():
    """None when up to date or offline, else {"version", "url", "sha256", "notes"}."""
    global last_error
    if core.IS_WINDOWS:
        last_error = None
        return None  # the macOS/Linux tarball is not a Windows source release
    last_error = None
    try:
        rel = json.loads(_get(API))
    except Exception as e:
        last_error = str(e)
        return None
    tag = rel.get("tag_name", "")
    if not tag or _vt(tag) <= _vt(VERSION):
        return None
    assets = {a["name"]: a for a in rel.get("assets", [])}
    if ASSET not in assets:
        return None
    sha = None
    if ASSET + ".sha256" in assets:
        try:
            sha = _get(assets[ASSET + ".sha256"]["browser_download_url"]).split()[0].decode()
        except Exception:
            sha = None
    if not sha:
        d = assets[ASSET].get("digest") or ""
        sha = d.split(":", 1)[1] if d.startswith("sha256:") else None
    if not sha:
        return None   # never apply an update that cannot be verified
    return {"version": tag.lstrip("vV"), "url": assets[ASSET]["browser_download_url"], "sha256": sha, "notes": rel.get("body") or ""}


def check_skeuse(current_version=None):
    """Latest Skeuse OS release on GitHub, or None when up to date / offline."""
    global last_skeuse_error
    if core.IS_WINDOWS:
        last_skeuse_error = None
        return None
    last_skeuse_error = None
    try:
        rel = json.loads(_get(SKEUSE_API))
    except Exception as e:
        last_skeuse_error = str(e)
        return None
    tag = rel.get("tag_name", "")
    if not tag:
        return None
    if current_version and _vt(tag) <= _vt(current_version):
        return None
    assets = {a["name"]: a for a in rel.get("assets", [])}
    if "release.json" not in assets:
        return None
    return {
        "version": tag,
        "url": f"https://github.com/{SKEUSE_REPO}/releases/download/{tag}/",
        "notes": rel.get("body") or "",
    }


def apply(info, progress=None, cancel=None):
    """Download, verify and copy the new files over this app's folder (data/ is kept)."""
    if core.IS_WINDOWS:
        raise StepError("Download and extract a Windows source ZIP to update the native Windows preview.")
    tmp = tempfile.mkdtemp(prefix="skeuse-update-")
    try:
        tar = core.download(info["url"], os.path.join(tmp, ASSET), "sha256", info["sha256"], progress, cancel)
        out = os.path.join(tmp, "new")
        os.makedirs(out)
        core.safe_extract_tar(tar, out)
        if not os.path.exists(os.path.join(out, "skeuse_installer.py")):
            raise StepError("The update package looks wrong; nothing was changed.")
        for name in os.listdir(out):
            if name in KEEP:
                continue
            src, dst = os.path.join(out, name), os.path.join(core.APP_DIR, name)
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst)
            elif os.path.lexists(dst):
                os.remove(dst)
            if os.path.isdir(src):
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def restart():
    os.execv(sys.executable, [sys.executable] + sys.argv)
