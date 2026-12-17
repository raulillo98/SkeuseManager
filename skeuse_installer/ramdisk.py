# Skeuse Manager - copies the activation files off an iOS 15.8.8 phone using Legacy iOS Kit's SSH ramdisk.
# Legacy iOS Kit (LukeZGD) is downloaded at run time; only its `--sshrd` mode is used.
import io
import json
import os
import plistlib
import re
import tarfile
import time

from . import core, restore
from .core import Proc, StepError

KIT_URL = "https://github.com/LukeZGD/Legacy-iOS-Kit/archive/refs/heads/main.tar.gz"
KIT_DIR = os.path.join(core.DATA, "legacy-ios-kit")
SSH_PORT = 6414  # the kit's iproxy port
DUMP_DIR = os.path.join(core.RECORDS_DIR, "dump")
NEED_CMDS = ["curl", "git", "xxd", "zip", "unzip", "ssh", "bash"]
SEARCH = ("/mnt2/mobile/Library /mnt2/mobile/Media/iTunes_Control /mnt2/root/Library "
          "/mnt2/containers/Data/System /mnt2/db /mnt2/wireless/Library/Preferences")
WANT = r"-name IC-Info.sisv -o -name 'activation_record*.plist' -o -name 'wildcard_record*.plist' -o -name data_ark.plist -o -name 'device_*_key.pem' -o -name com.apple.commcenter.device_specific_nobackup.plist"


def kit_dir():
    for d in (os.path.join(KIT_DIR, x) for x in (os.listdir(KIT_DIR) if os.path.isdir(KIT_DIR) else [])):
        if os.path.isfile(os.path.join(d, "restore.sh")):
            return d
    return None


def _patch_kit(d):
    """Patch Legacy iOS Kit's restore.sh so it never blocks on an interactive sudo prompt (idempotent)."""
    sh = os.path.join(d, "restore.sh")
    src = open(sh).read()
    changed = False
    patches = [
        # Never run its sudo package installer
        ('if [[ ! -s ../saved/firstrun || $(cat ../saved/firstrun) != "$platform_ver" || $check_fail == 1 ]]; then',
         'if [[ $check_fail == 1 ]]; then'),
        # Never run its sudo udev rule setup (Skeuse Manager installs its own udev rule via pkexec)
        ('install_udev_rules() {\n    local rule="/etc/udev/rules.d/99-libirecovery.rules"',
         'install_udev_rules() {\n    return\n    local rule="/etc/udev/rules.d/99-libirecovery.rules"'),
        # Never block on interactive sudo package installs inside Skeuse Manager
        ('install_depends() {\n    rm -f "../saved/firstrun"',
         'install_depends() {\n    if [[ $skeuse_dfu_only == 1 ]]; then\n        error "Missing required system tools. Install curl, git, xxd, zip, unzip, openssh-client, and usbmuxd, then try again."\n    fi\n    rm -f "../saved/firstrun"'),
        # Skeuse Manager always puts the iPhone SE in DFU before launching restore.sh; skip Normal-mode
        # ideviceinfo detection so another connected device (or a Skeuse-booted SE spoofing iPhone5,2) is never picked.
        ('    else\n        log "Finding device in Normal mode..."',
         '    elif [[ $skeuse_dfu_only == 1 ]]; then\n        log "Skipping Normal mode check (DFU mode)..."\n    else\n        log "Finding device in Normal mode..."'),
    ]
    for old, new in patches:
        if new in src:
            continue
        if src.count(old) != 1:
            raise StepError("The ramdisk tool changed upstream and this app doesn't know it yet.")
        src = src.replace(old, new)
        changed = True
    if changed:
        open(sh, "w").write(src)


def install_kit(progress, cancel):
    d = kit_dir()
    if d:
        _patch_kit(d)
        return d
    missing = [c for c in NEED_CMDS if not core.which(c)]
    if missing:
        raise StepError("These common tools are missing on this computer: " + ", ".join(missing) +
                        ".\nInstall them with your system's package manager (Skeuse Manager can't do that without admin rights), then try again.")
    os.makedirs(KIT_DIR, exist_ok=True)
    tgz = os.path.join(KIT_DIR, "kit.tar.gz")
    core.download(KIT_URL, tgz, progress=progress, cancel=cancel)
    core.safe_extract_tar(tgz, KIT_DIR)
    os.remove(tgz)
    d = kit_dir()
    if not d:
        raise StepError("The ramdisk tool downloaded but looks incomplete.")
    _patch_kit(d)
    for sub in ("bin/macos", "bin/linux/x86_64", "bin/linux/arm64"):
        p = os.path.join(d, sub)
        if os.path.isdir(p):
            for root, _, files in os.walk(p):
                for f in files:
                    try:
                        os.chmod(os.path.join(root, f), 0o755)
                    except OSError:
                        pass
    return d


def _flags():
    return ["--no-version-check", "--no-color", "--no-finder", "--old-menu", "--sshrd"]


RD_BUILD = "19H422"  # same build as the iOS 15.8.8 on the phone


class Ramdisk:
    def __init__(self, ctx):
        self.c = ctx
        self.proc = None
        self.ssh = None

    def boot(self, restorer):
        """Pwned DFU -> SSH ramdisk running; returns when root@127.0.0.1:6414 answers."""
        core.require_tethered_usb_support()
        c = self.c
        missing = [cmd for cmd in NEED_CMDS if not core.which(cmd)]
        if missing:
            raise StepError("These required tools are missing on this computer: " + ", ".join(missing) +
                            ".\nInstall them with your system's package manager (e.g. sudo apt install -y " +
                            " ".join("openssh-client" if x == "ssh" else x for x in missing) + "), then try again.")
        if core.IS_LINUX and not restore.has_udev_rule():
            raise StepError("USB_PERMISSION")
        d = install_kit(lambda a, b, r: c.progress(int(a * 100 / b) if b else None, f"Ramdisk tool  {a / 1e6:,.0f} MB"), c.cancel)
        c.sub("rd_dfu")
        restorer.ensure_dfu()
        c.sub("rd_boot")
        c.progress(None, "Building and booting the ramdisk (downloads a few files from Apple)...")
        ready = {"ok": False, "resets": 0, "ssh_stuck": False}

        def watch(line):
            if re.search(r"Password: alpine \| Port: ?%d|SSH Ramdisk Menu" % SSH_PORT, line):
                ready["ok"] = True
                return
            if "Sending ramdisk" in line or "Running ramdisk" in line:
                c.progress(None, "Starting the ramdisk on the phone...")
            elif "Booting, please wait" in line:
                c.progress(None, "Waiting for the ramdisk to start...")
            elif "Waiting for device" in line or "unplug and replug" in line.lower():
                c.progress(None, "Waiting for the ramdisk — unplug and replug the cable if it stays here.")
            if re.search(r"kex_exchange_identification|Connection reset by peer|Connection refused", line, re.I):
                ready["resets"] += 1
                if ready["resets"] == 3:
                    c.progress(None, "Waiting for the ramdisk — unplug and replug the cable if it stays here.")
                if ready["resets"] >= 60:  # ~120s of failed SSH handshakes over iproxy
                    ready["ssh_stuck"] = True
            elif line.strip():
                ready["resets"] = 0

        def prompt(text):
            if re.search(r"\[sudo\]|password|пароль|passwort|mot de passe|contraseña", text, re.I) and text.rstrip().endswith(":"):
                pw = c.ui.ask_sudo_password(text)
                if pw is None:
                    c.cancel.set()
                    self.proc.kill()
                    return
                self.proc.send(pw + "\n")
                return
            if re.search(r"Press Enter", text, re.I):
                self.proc.send("\n")
            elif "(y/N)" in text or "(Y/n)" in text:
                yes = c.ui.confirm("Legacy iOS Kit is asking", text, "Yes", cancel_label="No")
                self.proc.send(("y" if yes else "n") + "\n")

        cmd = ["bash", os.path.join(d, "restore.sh")] + _flags()
        c.log("$ restore.sh --sshrd ...")
        env = dict(os.environ, TERM="xterm", device_rd_build=RD_BUILD, skeuse_dfu_only="1")  # same SEP generation as the 15.8.8 SEP turdus installs
        self.proc = Proc(cmd, cwd=d, env=env, on_line=c.log, cancel=c.cancel)
        import threading
        res = {}

        def pump():
            try:
                res["rc"] = self.proc.wait(timeout=1800, watch=watch, prompt_cb=prompt)
            except BaseException as e:  # noqa: BLE001 - reported below
                res["err"] = e
        t = threading.Thread(target=pump, daemon=True)
        t.start()
        t0 = time.time()
        while not ready["ok"]:
            if "rc" in res or "err" in res:
                tail = "\n".join(self.proc.lines[-6:])
                if core.IS_LINUX and re.search(r"permission denied|LIBUSB_ERROR_ACCESS|Insufficient permissions", tail, re.I):
                    raise StepError("USB_PERMISSION")
                raise StepError("The ramdisk did not start.\n" + tail)
            if ready["ssh_stuck"]:
                self.proc.kill()
                hint = (" Run 'sudo systemctl stop usbmuxd && sudo usbmuxd -p -f' in a terminal, then unplug and replug the cable and try again."
                        if core.IS_LINUX else " Unplug and replug the cable, then try again.")
                raise StepError("The ramdisk started, but SSH could not connect (connection reset by peer)." + hint)
            if c.cancel.is_set():
                self.proc.kill()
                raise core.Cancelled()
            if time.time() - t0 > 1500:
                self.proc.kill()
                raise StepError("The ramdisk took too long to start.")
            time.sleep(0.5)

    def connect(self):
        import paramiko
        import socket
        last = None
        for _ in range(40):
            try:
                s = socket.create_connection(("127.0.0.1", SSH_PORT), timeout=10)
                tr = paramiko.Transport(s)
                tr.start_client(timeout=15)
                tr.auth_password("root", "alpine")
                self.ssh = tr
                return
            except Exception as e:  # not up yet
                last = e
                time.sleep(3)
        raise StepError(f"Could not log in to the ramdisk ({last}).")

    def run(self, cmd, timeout=120, raw=False):
        ch = self.ssh.open_session()
        ch.settimeout(timeout)
        ch.exec_command("export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:$PATH; " + cmd)
        out = b""
        while True:
            d = ch.recv(1 << 16)
            if not d:
                break
            out += d
        rc = ch.recv_exit_status()
        return rc, (out if raw else out.decode("utf-8", "replace"))

    def collect(self):
        """Mount the phone's data volume read-only and copy the activation files. Returns {name: path}."""
        c = self.c
        c.sub("rd_copy")
        self.run("mkdir -p /mnt1 /mnt2")
        # the ramdisk's own helper mounts both volumes (A9-Activator uses it); fall back to plain hfs mounts
        for cmd in ("mount_filesystems 2>&1",
                    "/sbin/mount_hfs /dev/disk0s1s1 /mnt1 2>&1; /sbin/mount_hfs /dev/disk0s1s2 /mnt2 2>&1"):
            rc, out = self.run(cmd + "; ls /mnt2/mobile >/dev/null 2>&1 && echo MOUNTED")
            c.log(out.strip())
            if "MOUNTED" in out:
                break
        else:
            raise StepError("The phone's data volume could not be mounted from the ramdisk. See the log for the mount output.")
        rc, out = self.run(f"find {SEARCH} \\( {WANT} \\) -type f 2>/dev/null")
        paths = [p.strip() for p in out.splitlines() if p.startswith("/mnt2/")]
        c.log("Found: " + ", ".join(p[6:] for p in paths) if paths else "Found nothing.")
        if not paths:
            raise StepError("The activation files were not found on the phone. Was it activated and left at the Home screen?")
        self.run("[ -d /mnt1/System ] || /sbin/mount_hfs /dev/disk0s1s1 /mnt1 2>&1")  # mount_filesystems tries APFS first
        fdir = "/mnt1/System/Library/Caches/com.apple.factorydata"
        rc, out = self.run(f"find {fdir} -type f 2>/dev/null")
        fpaths = [p.strip() for p in out.splitlines() if p.startswith(fdir)]
        if not fpaths:  # iOS 15 keeps it elsewhere; look, and log where
            rc, out = self.run("find /mnt1/System/Library /mnt1/usr/standalone /mnt2/mobile/Library /mnt2/root/Library /mnt6 "
                               "-maxdepth 5 -iname '*factorydata*' 2>/dev/null | head -20", timeout=60)
            c.log("factorydata search: " + (out.strip().replace("\n", " | ") or "nothing"))
        c.log(f"Factory data files: {len(fpaths)}")
        # copy file by file so one unreadable file is skipped (and named) instead of hanging the whole copy
        diagnosed = False
        tarball, factory = io.BytesIO(), io.BytesIO()
        with tarfile.open(fileobj=tarball, mode="w") as tt, tarfile.open(fileobj=factory, mode="w") as ft:
            for p in paths + fpaths:
                try:
                    rc, data = self.run(f"cat '{p}'", timeout=20, raw=True)
                except Exception as e:
                    c.log(f"SKIPPED (unreadable): {p} ({e!r})")
                    try:
                        self.ssh.close()
                    except Exception:
                        pass
                    self.connect()
                    if not diagnosed:
                        diagnosed = True
                        for q in ("mount | grep mnt", "ls -l /mnt2/mobile/Library/FairPlay/iTunes_Control/iTunes/", "ps aux | grep -E 'cat|dd|find' | head"):
                            try:
                                c.log(f"diag {q}: " + self.run(q, timeout=8)[1].strip())
                            except Exception as e2:
                                c.log(f"diag {q}: {e2!r}")
                    continue
                if rc != 0:
                    c.log(f"SKIPPED (cat failed): {p}")
                    continue
                c.log(f"copied {len(data):>8} B  {p}")
                tf, name = (ft, p[len("/mnt1/System/Library/Caches/"):]) if p.startswith("/mnt1/") else (tt, p[len("/mnt2/"):])
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        tarball, factory = tarball.getvalue(), factory.getvalue()
        if len(fpaths) == 0:
            factory = b""
        os.makedirs(core.RECORDS_DIR, exist_ok=True)
        with open(os.path.join(core.RECORDS_DIR, "ramdisk_dump.tar"), "wb") as f:
            f.write(tarball)
        self.run("umount /mnt2 /mnt1 2>/dev/null; sync")
        return extract_dump(tarball, factory)

    def recreate_var(self, data_tar):
        """iOS 6 stalls on the data-protected /var the restore makes: rebuild it as plain HFS from data.tar."""
        import gzip
        c = self.c
        c.sub("rd_var")
        rc, out = self.run("mount | grep disk0s1s; ls /dev/disk0s1s2 /dev/rdisk0s1s2", timeout=20)
        if "disk0s1s" in out.split("/dev/disk0s1s2")[0] and "on /mnt" in out:
            raise StepError("A phone volume is already mounted in the ramdisk. Restart the step.")
        c.progress(None, "Rebuilding the data volume...")
        rc, out = self.run("dd if=/dev/zero of=/dev/rdisk0s1s2 bs=1048576 count=8 2>&1; mkdir -p /mnt2; "
                           "/sbin/newfs_hfs -s -J -v Data /dev/rdisk0s1s2 2>&1 && /sbin/mount_hfs /dev/disk0s1s2 /mnt2 2>&1; mount | grep mnt2", timeout=120)
        c.log(out.strip())
        if "/mnt2" not in out or "protect" in out:
            raise StepError("The data volume could not be recreated.")
        raw = gzip.compress(open(data_tar, "rb").read(), 1)
        ch = self.ssh.open_session()
        ch.settimeout(900)
        ch.exec_command("export PATH=/usr/bin:/bin:/usr/sbin:/sbin:$PATH; cd /mnt2 && gunzip -c | tar --numeric-owner -xpf - 2>&1; echo TAR_RC=$?")
        for i in range(0, len(raw), 1 << 16):
            if c.cancel.is_set():
                raise core.Cancelled()
            ch.sendall(raw[i:i + (1 << 16)])
            c.progress(int(i * 100 / len(raw)), "Writing the data volume...")
        ch.shutdown_write()
        out = b""
        while True:
            d = ch.recv(1 << 16)
            if not d:
                break
            out += d
        c.log(out.decode("utf-8", "replace").strip()[-400:])
        if b"TAR_RC=0" not in out:
            raise StepError("Writing the data volume failed.")
        rc, out = self.run("mkdir -p /mnt2/wireless/baseband_data && chown 25:25 /mnt2/wireless/baseband_data && chmod 755 /mnt2/wireless/baseband_data; "
                           "nvram -d obliteration 2>/dev/null; nvram -d boot-command 2>/dev/null; "
                           "ls -ln /mnt2 | head -30; sync; umount /mnt2; echo UMOUNT=$?", timeout=120)
        c.log(out.strip())
        if "UMOUNT=0" not in out:
            raise StepError("The data volume did not unmount cleanly.")

    def _put(self, path, data):
        """Write bytes to a ramdisk path and read them back; True when they match."""
        ch = self.ssh.open_session()
        ch.settimeout(120)
        ch.exec_command(f"cat > '{path}'")
        ch.sendall(data)
        ch.shutdown_write()
        ch.recv_exit_status()
        _, back = self.run(f"cat '{path}'", raw=True)
        return back == data

    def fix_ios6_system(self):
        """launchctl + sshd host key fixes on the iOS 6 system volume (see ios6_fixes.py). Never fatal: logs and moves on."""
        from . import ios6_fixes as fx
        c = self.c
        c.progress(None, "Fixing the system volume...")
        rc, out = self.run("mkdir -p /mnt1; mount | grep -q ' on /mnt1 ' || /sbin/mount_hfs /dev/disk0s1s1 /mnt1 2>&1; mount | grep ' on /mnt1 '", timeout=60)
        if "/mnt1" not in out:
            c.log("system volume fixes skipped: could not mount the system volume: " + out.strip())
            return
        try:
            _, data = self.run(f"cat {fx.LAUNCHCTL}", raw=True)
            new, msg = fx.patch_launchctl(data) if data else (None, "no launchctl on the system volume")
            if new:
                tmp = fx.LAUNCHCTL + ".skeuse_tmp"
                if self._put(tmp, new):
                    _, o = self.run(f"[ -f {fx.LAUNCHCTL_ORIG} ] || cp -p {fx.LAUNCHCTL} {fx.LAUNCHCTL_ORIG}; "
                                    f"chown 0:0 {tmp} && chmod 555 {tmp} && mv -f {tmp} {fx.LAUNCHCTL} && echo LC_OK")
                    msg = msg if "LC_OK" in o else "launchctl patch could not be installed: " + o.strip()
                else:
                    self.run(f"rm -f {tmp}")
                    msg = "launchctl patch upload did not verify; left unchanged"
            c.log(msg)
            _, o = self.run(f"ls {fx.SSH_DIR}/ssh_host_rsa_key 2>/dev/null")
            if "ssh_host_rsa_key" not in o:
                key, pub = fx.make_host_key()
                self.run(f"mkdir -p {fx.SSH_DIR}")
                ok = self._put(f"{fx.SSH_DIR}/ssh_host_rsa_key", key) and self._put(f"{fx.SSH_DIR}/ssh_host_rsa_key.pub", pub)
                self.run(f"cd {fx.SSH_DIR} && chown 0:0 ssh_host_rsa_key ssh_host_rsa_key.pub && chmod 600 ssh_host_rsa_key && chmod 644 ssh_host_rsa_key.pub")
                c.log("sshd host key created" if ok else "sshd host key upload did not verify")
        finally:
            _, o = self.run("sync; umount /mnt1; echo UMOUNT=$?", timeout=120)
            c.log(o.strip())

    def collect_debug_report(self):
        """Read-only diagnostic dump of NVRAM, rootfs, SEP loader, system/crash logs, and activation presence."""
        c = self.c
        c.sub("rd_dump")
        c.progress(10, "Mounting phone volumes (read-only)...")
        sections = []

        def run_sec(title, cmd, timeout=45):
            rc, out = self.run(cmd, timeout=timeout)
            sections.append(f"=== {title} (rc={rc}) ===\n{out.strip()}\n")

        run_sec("RAMDISK SYSTEM & NVRAM",
                "uname -a; echo '--- nvram -p ---'; nvram -p 2>&1; echo '--- disks ---'; ls -la /dev/disk0* 2>&1")
        run_sec("MOUNT VOLUMES (READ-ONLY)",
                "mkdir -p /mnt1 /mnt2; "
                "mount | grep mnt || true; "
                # the iOS 15 ramdisk's mount_hfs rejects "-o rdonly" ("Invalid argument"): fall back to a plain mount
                "/sbin/mount_hfs -o rdonly /dev/disk0s1s1 /mnt1 2>&1 || /sbin/mount_hfs /dev/disk0s1s1 /mnt1 2>&1; "
                "/sbin/mount_hfs -o rdonly /dev/disk0s1s2 /mnt2 2>&1 || /sbin/mount_hfs /dev/disk0s1s2 /mnt2 2>&1; "
                "df -h /mnt1 /mnt2 2>&1; mount 2>&1")
        c.progress(30, "Checking rootfs and SEP firmware...")
        run_sec("ROOTFS CHECKS (/mnt1)",
                "cat /mnt1/etc/skeuse_release 2>/dev/null || echo '(no /etc/skeuse_release)'; "
                "echo '--- fstab ---'; cat /mnt1/private/etc/fstab 2>&1; "
                "echo '--- sep-firmware ---'; ls -la /mnt1/usr/standalone/firmware/ 2>&1; "
                "echo '--- skeuse binaries ---'; ls -la /mnt1/usr/libexec/skeuse* /mnt1/usr/lib/libSkeuSE* 2>&1; "
                "echo '--- skeuse launchdaemons ---'; ls -la /mnt1/System/Library/LaunchDaemons/com.skeuse* /mnt1/System/Library/SkeuSELaunchDaemons/ 2>&1; "
                "echo '--- dyld cache ---'; ls -la /mnt1/System/Library/Caches/com.apple.dyld/ 2>&1")
        c.progress(50, "Checking /var, keybags, and activation presence...")
        run_sec("DATA VOLUME & ACTIVATION PRESENCE (/mnt2)",
                "ls -la /mnt2 2>&1; "
                "echo '--- /mnt2/keybags ---'; ls -la /mnt2/keybags 2>&1; "
                "echo '--- /mnt2/log ---'; ls -la /mnt2/log 2>&1; "
                "echo '--- activation files (presence only) ---'; "
                "ls -la /mnt2/root/Library/Lockdown/activation_records/ "
                "/mnt2/mobile/Library/FairPlay/iTunes_Control/iTunes/IC-Info.sisv "
                "/mnt2/wireless/Library/Preferences/com.apple.commcenter* 2>&1")
        c.progress(65, "Reading SEP loader and system logs...")
        run_sec("SKEUSE SEP LOADER LOG (/mnt2/log/skeuse_seploader.log)",
                "cat /mnt2/log/skeuse_seploader.log 2>&1")
        run_sec("OTHER /mnt2/log FILES (tail 80 each)",
                "for f in /mnt2/log/*; do "
                "  [ -f \"$f\" ] || continue; "
                "  [ \"$(basename \"$f\")\" = 'skeuse_seploader.log' ] && continue; "
                "  echo \"--- $f ---\"; tail -n 80 \"$f\" 2>&1; "
                "done")
        run_sec("APPLESUPPORT GENERAL.LOG (tail 150)",
                "tail -n 150 /mnt2/mobile/Library/Logs/AppleSupport/general.log 2>&1")
        c.progress(85, "Reading recent CrashReporter and panic logs...")
        run_sec("CRASHREPORTER & PANICS",
                "ls -lt /mnt2/mobile/Library/Logs/CrashReporter /mnt2/mobile/Library/Logs/CrashReporter/Panics /mnt2/logs 2>&1 | head -n 60; "
                "for f in $(ls -t /mnt2/mobile/Library/Logs/CrashReporter/* /mnt2/mobile/Library/Logs/CrashReporter/Panics/* 2>/dev/null | head -n 6); do "
                "  [ -f \"$f\" ] || continue; "
                "  echo \"--- $f ---\"; head -n 220 \"$f\" 2>&1; "
                "done", timeout=60)
        c.progress(95, "Unmounting volumes...")
        self.run("umount /mnt1 /mnt2 2>/dev/null; sync", timeout=30)
        return "\n".join(sections)

    def reboot(self):
        try:
            self.run("/sbin/reboot", timeout=10)
        except Exception:
            pass
        try:
            if self.ssh:
                self.ssh.close()
        except Exception:
            pass
        time.sleep(3)
        if self.proc:
            self.proc.kill()
        if core.IS_LINUX:
            from . import phone
            phone.ensure_usbmuxd(self.c.log, interactive=False)


def extract_dump(tarball, factory=b""):
    """Unpack the dump and pick the files iOS 6 needs. Returns a dict and writes data/activation/manifest.json."""
    import shutil
    shutil.rmtree(DUMP_DIR, ignore_errors=True)
    os.makedirs(DUMP_DIR)
    with tarfile.open(fileobj=io.BytesIO(tarball)) as t:
        core.safe_extract_tar_obj(t, DUMP_DIR)
    found = {}
    if factory:
        fdir = os.path.join(DUMP_DIR, "_factory")
        os.makedirs(fdir)
        with tarfile.open(fileobj=io.BytesIO(factory)) as t:
            core.safe_extract_tar_obj(t, fdir)
        found["factorydata"] = os.path.join(fdir, "com.apple.factorydata")
    for root, _, files in os.walk(DUMP_DIR):
        for f in files:
            p = os.path.join(root, f)
            if f == "IC-Info.sisv" and os.path.getsize(p) > 0:
                if "ic_info" not in found or "/mobile/Library/" in p:  # the user-visible copy wins over the container one
                    found["ic_info"] = p
            elif f == "activation_record.plist":
                found.setdefault("activation_record", p)
            elif f == "com.apple.commcenter.device_specific_nobackup.plist":
                found["commcenter"] = p
            elif f == "data_ark.plist":  # mobileactivationd's ark (containers/.../internal/) holds the device key
                found["mad_ark" if ("/internal/" in p or "/mad/" in p) else "data_ark"] = p
    if "ic_info" not in found:
        raise StepError("IC-Info.sisv was not readable on the phone (it may be empty or protected).")
    if "activation_record" in found:
        try:
            plistlib.load(open(found["activation_record"], "rb"))
        except Exception:
            raise StepError("The activation record on the phone is unreadable (it may be encrypted).")
    found.update(extract_device_key(found))
    with open(os.path.join(core.RECORDS_DIR, "manifest.json"), "w") as f:
        json.dump(found, f, indent=1)
    return found


def _as_bytes(v):
    return v if isinstance(v, bytes) else str(v).encode()


def extract_device_key(found):
    """iOS 15.8.8 keeps the activation key pair as PEM in mad/data_ark.plist. Verify it matches DeviceCertificate."""
    out = {}
    if "mad_ark" not in found:
        return out
    try:
        ark = plistlib.load(open(found["mad_ark"], "rb"))
        priv, pub = ark.get("PrivateKey"), ark.get("PublicKey")
    except Exception:
        return out
    if not priv:
        return out
    priv = _as_bytes(priv)
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        key = serialization.load_pem_private_key(priv, None)
        rec = plistlib.load(open(found["activation_record"], "rb"))
        cert = x509.load_pem_x509_certificate(_as_bytes(rec["DeviceCertificate"]))
        if cert.public_key().public_numbers() != key.public_key().public_numbers():
            raise StepError("The device key found on the phone does not match its activation certificate.")
        pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.PKCS1)
    except StepError:
        raise
    except Exception:
        return out  # keep nothing rather than something unverified
    for name, data in (("device_private_key", priv), ("device_public_key", _as_bytes(pub))):
        path = os.path.join(core.RECORDS_DIR, name + ".pem")
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, 0o600)
        out[name] = path
    return out


def saved():
    p = os.path.join(core.RECORDS_DIR, "manifest.json")
    try:
        m = json.load(open(p))
    except (OSError, ValueError):
        return None
    return m if m.get("ic_info") and os.path.exists(m["ic_info"]) else None
