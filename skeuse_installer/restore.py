# Skeuse Manager - the turdus_merula restore + tethered boot flow, used for iOS 15.8.8 and for Skeuse.
#   turdusra1n -D ; turdus_merula --get-shcblock IPSW ; turdusra1n -D ; turdus_merula -o --load-shcblock SHC IPSW
#   turdusra1n -g ; turdusra1n -g -i SEP.img4 -C SHC ; turdusra1n -TP PTEBLOCK
import glob
import os
import time
import re
import shutil
import subprocess

from . import core
from .core import Cancelled, Proc, StepError

BOOTARGS_SKEUSE = "debug=0x14e wdt=-1 amfi_get_out_of_my_way=1 cs_enforcement_disable=1"
USB_DENIED = re.compile(r"permission denied|LIBUSB_ERROR_ACCESS|Insufficient permissions|not permitted", re.I)

UDEV_RULE = 'SUBSYSTEM=="usb", ATTR{idVendor}=="05ac", MODE="0666", TAG+="uaccess"\n'
UDEV_RULE_PATHS = (
    "/etc/udev/rules.d/39-skeuse-apple-dfu.rules",
    "/etc/udev/rules.d/99-libirecovery.rules",
)


def has_udev_rule():
    """Linux only: True if a udev rule already grants user access to Apple DFU/Recovery USB devices."""
    return any(os.path.exists(p) for p in UDEV_RULE_PATHS)


def install_udev_rule():
    """Linux only: let the current user talk to Apple devices in DFU. Shows the system's own password dialog."""
    if core.IS_WSL:
        # WSLg does not guarantee a running polkit agent. Ask the user to run
        # the one-time rule command in an Ubuntu terminal instead of retrying.
        return False
    cmd = ("printf '%s' '" + UDEV_RULE.replace("'", "") + "' > /etc/udev/rules.d/39-skeuse-apple-dfu.rules"
           " && udevadm control --reload-rules && udevadm trigger")
    if core.which("pkexec"):
        return subprocess.run(["pkexec", "sh", "-c", cmd]).returncode == 0
    return False


def udev_rule_instructions():
    message = (
        "Open Ubuntu and run this one-time command to allow your Linux user to access Apple DFU/Recovery USB:\n\n"
        "sudo tee /etc/udev/rules.d/39-skeuse-apple-dfu.rules >/dev/null <<'EOF'\n"
        "SUBSYSTEM==\"usb\", ATTR{idVendor}==\"05ac\", MODE=\"0666\", TAG+=\"uaccess\"\n"
        "EOF\n"
        "sudo udevadm control --reload-rules\n"
        "sudo udevadm trigger\n\n"
    )
    if core.IS_WSL:
        return message + "Then attach the phone to WSL again with usbipd and retry. WSL may also need systemd/udev enabled."
    return message.replace("Open Ubuntu and ", "Could not install the udev rule automatically. ")


BOOT_DIR = os.path.join(core.DATA, "boot")


def boot_files_ready():
    return os.path.exists(os.path.join(BOOT_DIR, "pteblock.bin"))


class Restorer:
    def __init__(self, ctx):
        self.c = ctx  # RunContext (stages.py)
        d = ctx.turdus
        self.bin = os.path.join(d, "bin")
        self.cwd = d  # turdusra1n/turdus_merula keep blocks in ./block and ./image4

    # -------------------------------------------------------------- tool runner
    def _run(self, exe, args, watch=None, timeout=None, line_cb=None):
        cmd = [os.path.join(self.bin, exe)] + list(args)
        self.c.log("$ " + " ".join(os.path.basename(x) if i == 0 else x for i, x in enumerate(cmd)))
        p = Proc(cmd, cwd=self.cwd, on_line=line_cb or self.c.log, cancel=self.c.cancel)
        picked = {"n": False}

        def w(line):  # turdus lists the signed firmwares (the SEP source) and waits; take the first
            if not picked["n"] and re.match(r"\s*\[1\]\s", line):
                picked["n"] = True
                p.send("1\n")
            if "Process will start" in line:  # tool's own DFU helper: drop it, our wizard guides instead
                dropped["n"] = True
                p.kill()
            if watch:
                return watch(line)
        dropped = {"n": False}
        rc = p.wait(timeout=timeout, watch=w)
        if dropped["n"]:
            raise StepError("The phone dropped out of DFU mode.")
        joined = "\n".join(p.lines[-40:])
        if rc != 0 and core.IS_LINUX and USB_DENIED.search(joined):
            raise StepError("USB_PERMISSION")
        return rc, p.lines

    def _newest(self, pattern):
        files = glob.glob(os.path.join(self.cwd, pattern))
        return max(files, key=os.path.getmtime) if files else None

    # -------------------------------------------------------------- DFU
    def ensure_dfu(self):
        core.require_tethered_usb_support()
        if core.IS_LINUX and not has_udev_rule():
            raise StepError("USB_PERMISSION")
        for _ in range(12):  # the phone drops off USB for a moment between steps; give it time before asking
            if core.device_mode() in ("dfu", "pwned-dfu"):
                return
            time.sleep(0.5)
        self.c.ui.dfu_wizard()  # blocks until the device shows up in DFU or the user cancels
        if core.device_mode() not in ("dfu", "pwned-dfu"):
            raise StepError("The phone did not enter DFU mode.")

    def pwn(self):
        """DFU -> pwned DFU (checkm8). Retries here, without redoing earlier steps, until it works or the user stops."""
        n = 0
        while True:
            self.ensure_dfu()
            if core.device_mode() == "pwned-dfu":
                return
            rc, _ = self._run("turdusra1n", ["-D"], timeout=180)
            if rc == 0:
                return
            n += 1
            self.c.log("The exploit did not take.")
            if not self.c.ui.confirm("The phone didn't unlock",
                                     "This sometimes needs a few tries. Unplug and replug the cable if it keeps failing. "
                                     "You'll be guided into DFU mode again.", "Try again", cancel_label="Stop"):
                raise Cancelled()
            self.c.ui.dfu_wizard()

    def _retry(self, what, fn):
        """Run fn; on a StepError offer to repeat just this part."""
        while True:
            try:
                return fn()
            except StepError as e:
                if str(e) == "USB_PERMISSION" or not self.c.ui.confirm("Something went wrong", str(e), "Try again", cancel_label="Stop"):
                    raise
                self.c.log(f"Retrying: {what}")

    # -------------------------------------------------------------- restore
    def restore(self, ipsw, label, final=False):
        c = self.c
        c.sub("dfu1")
        self.pwn()
        c.sub("keys")

        def get_block():
            self.pwn()  # no-op while still in pwned DFU; re-enters DFU after a failed try
            for f in glob.glob(os.path.join(self.cwd, "block/*restore-shcblock*")):
                os.remove(f)  # stale blocks from an earlier IPSW (e.g. 10.3.3) would hide a failed run
            hint = "If this stays at 100% for more than ~15 seconds, unplug and replug the cable."
            c.ui.set_progress(None, f"Reading security keys... {hint}")

            def watch_keys(line):
                m = re.search(r"(\d{1,3})(?:\.\d+)?\s*%", line)
                if m:
                    pct = min(100, int(m.group(1)))
                    c.ui.set_progress(pct, hint if pct >= 100 else f"Reading security keys ({pct}%)... {hint}")

            rc, _ = self._run("turdus_merula", ["--get-shcblock", ipsw], watch=watch_keys, timeout=900)
            shc = self._newest("block/*restore-shcblock*")
            if rc != 0 or not shc:
                raise StepError("Could not read the SEP key block from the phone.")
            return shc
        shc = self._retry("key block", get_block)
        c.log(f"shcblock: {os.path.basename(shc)}")
        c.sub("dfu2")
        self.pwn()
        c.sub("restore")
        sent = {"yes": False}
        picked2 = {"n": False}

        def watch(line):
            m = re.search(r"(\d{1,3})(?:\.\d+)?\s*%", line)
            if m:
                c.progress(int(m.group(1)))
            if not picked2["n"] and re.match(r"\s*\[1\]\s", line):
                picked2["n"] = True
                proc.send("1\n")
            if not sent["yes"] and "YES" in line and re.search(r"type|enter|confirm|continue", line, re.I):
                sent["yes"] = True
                proc.send("YES\n")

        cmd = [os.path.join(self.bin, "turdus_merula"), "-o", "-P", "--load-shcblock", shc, ipsw]
        c.log("$ turdus_merula -o -P --load-shcblock <block> <ipsw>")
        proc = Proc(cmd, cwd=self.cwd, on_line=c.log, cancel=c.cancel)
        rc = proc.wait(timeout=7200, watch=watch)
        text = "\n".join(proc.lines[-60:])
        if rc != 0:
            if core.IS_LINUX and USB_DENIED.search(text):
                raise StepError("USB_PERMISSION")
            raise StepError("The restore did not finish.\n" + "\n".join(proc.lines[-4:]))
        c.progress(100)

    # -------------------------------------------------------------- boot blocks + tethered boot
    def _sep_img4(self):
        f = self._newest("image4/*signed-SEP.img4")
        if not f:
            raise StepError("The restore did not leave the SEP file needed to boot. Run the restore again.")
        return f

    def save_boot_files(self):
        """Keep the boot key blocks for 'Boot my phone'; the phone needs them after every power-off."""
        os.makedirs(BOOT_DIR, exist_ok=True)
        for pat, name in (("block/*current-pteblock*", "pteblock.bin"), ("block/*current-shcblock*", "shcblock.bin")):
            f = self._newest(pat)
            if f:
                shutil.copy2(f, os.path.join(BOOT_DIR, name))

    def boot(self, skeuse=False, reuse_blocks=False):
        c = self.c
        if not reuse_blocks:
            c.sub("blocks")

            def blocks1():
                self.ensure_dfu()
                for f in glob.glob(os.path.join(self.cwd, "block/*current-shcblock*")):
                    os.remove(f)  # stale ones would hide a failed run
                rc, _ = self._run("turdusra1n", ["-g"], timeout=300)
                shc = self._newest("block/*current-shcblock*")
                if rc != 0 or not shc:
                    raise StepError("Could not read the boot key block (step 1 of 2).")
                return shc
            shc = self._retry("boot block 1", blocks1)

            def blocks2():
                self.ensure_dfu()
                for f in glob.glob(os.path.join(self.cwd, "block/*current-pteblock*")):
                    os.remove(f)  # stale ones would hide a failed run
                self._run("turdusra1n", ["-g", "-i", self._sep_img4(), "-C", shc], timeout=300)
                if not self._newest("block/*current-pteblock*"):
                    raise StepError("Could not read the boot key block (step 2 of 2).")
            self._retry("boot block 2", blocks2)
        if not reuse_blocks:
            self.save_boot_files()
        pte = os.path.join(BOOT_DIR, "pteblock.bin") if reuse_blocks and boot_files_ready() else self._newest("block/*current-pteblock*")
        if not pte:
            raise StepError("The saved boot files are missing. Run the install once so they are saved.")
        c.sub("boot")

        def go():
            self.ensure_dfu()
            args = ["-TP", pte]
            if skeuse:
                # Never pass -V alongside -e: turdusra1n does snprintf(buf, 0x100, "%s -v", buf) (UB),
                # which on Linux glibc wipes buf to " -v" and drops all extra boot args (#15).
                args += ["-K", c.kpf_noop, "-e", BOOTARGS_SKEUSE + " -v"]
            rc, lines = self._run("turdusra1n", args, timeout=300)
            if rc != 0:
                raise StepError("The phone did not start. Unplug it, then try this step again.\n" + "\n".join(lines[-3:]))
        self._retry("tethered boot", go)
