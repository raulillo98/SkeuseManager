# Skeuse Manager - the whole install as a list of steps. No Tk in here; the GUI implements `ui`.
import os
import threading
import traceback
import time

from . import build, core, phone, phone_update, ramdisk, restore, toolchain
from .core import Cancelled, StepError

STEPS = [
    ("prep", "Get ready", "Download tools and firmware"),
    ("ios15", "Install iOS 15.8.8", "The phone that gets activated"),
    ("activate", "Activate", "Set up the phone"),
    ("save", "Save activation", "Copy activation off the phone"),
    ("build", "Build Skeuse", "Create the iOS 6 system"),
    ("ios1033", "Prepare iOS 10.3.3", "Resets storage for iOS 10"),
    ("ios6", "Install iOS 6", "Put Skeuse on the phone"),
    ("finish", "Finish up", "Restore activation, secure SSH"),
]

PREP_SUBS = [("libs", "Helper libraries"), ("turdus", "turdus_merula"), ("ipsw15", "iOS 15.8.8 firmware"),
             ("ipsw1033", "iOS 10.3.3 firmware"), ("ipsw10", "iOS 10.2.1 firmware"), ("ipsw6", "iOS 6.1.4 firmware"),
             ("ipsw7", "iOS 7.1.2 firmware")]
RESTORE_SUBS = [("dfu1", "Enter DFU mode"), ("keys", "Read security keys"), ("dfu2", "Enter DFU mode again"),
                ("restore", "Install the system"), ("blocks", "Prepare to start"), ("boot", "Start the phone")]
BUILD_SUBS = [("Download Skeuse", "Download Skeuse"), ("Unpacking iOS 6.1.4", "Unpack iOS 6.1.4"), ("Packaging the Skeuse system", "Package the system"),
              ("Packaging the kernel (AMFI + camera + sign-in fix)", "Package the kernel"),
              ("Building the iOS 6 disk image (this is the long one)", "Build the disk image")]
BUILD_SUBS_7 = [("Download Skeuse", "Download Skeuse"), ("Unpacking iOS 7.1.2", "Unpack iOS 7.1.2"), ("Packaging the Skeuse system", "Package the system"),
                ("Packaging the kernel (AMFI + camera + sign-in fix)", "Package the kernel"),
                ("Building the iOS 7 disk image (this is the long one)", "Build the disk image")]
SAVE_SUBS = [("rd_dfu", "Enter DFU mode"), ("rd_boot", "Start the ramdisk"), ("rd_copy", "Copy activation files"), ("rd_back", "Restart iOS 15.8.8")]
FINISH_SUBS = [("wait", "Wait for Skeuse"), ("records", "Apply activation"), ("restart", "Restart"), ("apps", "Veteris"), ("ssh", "Secure SSH")]
UPDATE_SUBS = [
    ("prep", "Download Skeuse update"),
    ("rd_dfu", "Enter DFU mode"),
    ("rd_boot", "Start the ramdisk"),
    ("inspect", "Check what needs updating"),
    ("prepare", "Prepare updated files"),
    ("apply", "Update the phone"),
    ("boot", "Start the phone"),
]


SKIPPED = {"hack": {"ios15", "activate", "save"}}
# iOS 7 (experimental): no activation or SSH yet, so the first run is just "does it boot".
SKIPPED_IOS7 = {"ios15", "activate", "save", "finish"}
DEV = os.path.dirname(core.APP_DIR)   # the Skeuse checkout this app lives in
IOS7_IPSW = os.path.join(DEV, "work", "ipsw", "SkeuSE_iPhoneSE_iOS7_14D27.ipsw")
IOS7_DATA = os.path.join(DEV, "work", "ios7", "flash", "data.tar")


def is_ios7(state):
    return state.get("ios") == "7"


def skipped(state):
    return SKIPPED_IOS7 if is_ios7(state) else SKIPPED.get(state.get("mode"), set())

ENHANCEMENTS = [
    ("safari",   "Safari (Modern WebKit)",     "Built-in modern WebKit renderer (uncheck if using a third-party WebKit port)"),
    ("weather",  "Weather Fix",                "Live weather via Open-Meteo"),
    ("stocks",   "Stocks Fix",                 "Live stocks via Yahoo Finance"),
    ("maps",     "Maps Fix",                   "Working Maps tiles and search"),
    ("appstore", "App Store & Veteris Hooks",  "Fixes legacy App Store / Veteris compatibility"),
    ("facetime", "FaceTime Fix",               "Renewed device certificate support for FaceTime"),
    ("music",    "Music Cover Flow Fix",       "Prevents Cover Flow crashes in Music.app"),
    ("ios7api",  "iOS 7 API Compatibility",    "Adds missing iOS 7 selectors for newer apps"),
    ("tweaks",   "Cydia Substrate / Tweaks",   "Loads MobileSubstrate tweaks with crash-loop guard"),
]

ACTIVATION_INFO = [
    ("Activation", "activation",
     "Uses your phone's real activation from Apple.\n\n"
     "How: you activate iOS 15.8.8 first (about 20 extra minutes); its activation files are copied to iOS 6.\n\n"
     "Needs an iCloud sign-in on iOS 15.8.8 so iMessage and FaceTime can carry over (untested on iOS 6)."),
    ("Hacktivation", "hack",
     "Unlocks iOS 6 with a patch, without Apple.\n\n"
     "How: skips the iOS 15.8.8 setup entirely. Faster.\n\n"
     "Won't work: iMessage, FaceTime, iCloud, App Store sign-in, push notifications."),
]


class Ctx:
    def __init__(self, ui, state, cancel):
        self.ui, self.state, self.cancel = ui, state, cancel
        self.turdus = None
        self.kpf_noop = None
        self.ipsw10 = self.ipsw1033 = self.ipsw15 = self.ipsw6 = self.ipsw7 = self.skeuse_ipsw = None
        self._subs = []

    def log(self, s):
        self.ui.log(s)

    def subs(self, items):
        self._subs = [k for k, _ in items]
        self.ui.set_subs(items, None)

    def sub(self, key):
        self.ui.set_subs(None, key)
        self.ui.set_progress(None, "")

    def progress(self, pct, text=""):
        self.ui.set_progress(pct, text)


def _dl_progress(ctx, label):
    def cb(done, total, rate):
        pct = int(done * 100 / total) if total else None
        ctx.progress(pct, f"{label}  {done / 1e6:,.0f} / {total / 1e6:,.0f} MB  ·  {rate / 1e6:.1f} MB/s")
    return cb


# ---------------------------------------------------------------- steps
def step_prep(c):
    if is_ios7(c.state):
        mode = "hack"
    else:
        mode = c.ui.pick_activation(ACTIVATION_INFO)
        if not mode:
            raise Cancelled()
    c.state.set("mode", mode)
    c.ui.set_skipped(skipped(c.state))
    ios7 = is_ios7(c.state)
    c.ui.headline("Getting everything ready", "Downloading the tools and firmware.")
    c.subs([x for x in PREP_SUBS if not ((ios7 or mode == "hack") and x[0] == "ipsw15")
            and not (ios7 and x[0] == "ipsw6") and not (not ios7 and x[0] == "ipsw7")])
    c.sub("libs")
    if not toolchain.libs_ready():
        toolchain.install_libs(c.log, c.cancel)
    c.sub("turdus")
    c.turdus = toolchain.install_turdus(_dl_progress(c, "turdus_merula"), c.cancel)
    c.kpf_noop = toolchain.make_kpf_noop(c.turdus)
    if not ios7 and mode != "hack":
        c.sub("ipsw15")
        c.ipsw15 = toolchain.ensure_ipsw(toolchain.IPSW15, _dl_progress(c, "iOS 15.8.8"), c.cancel)
    c.sub("ipsw1033")
    c.ipsw1033 = toolchain.ensure_ipsw(toolchain.IPSW1033, _dl_progress(c, "iOS 10.3.3"), c.cancel)
    c.sub("ipsw10")
    c.ipsw10 = toolchain.ensure_ipsw(toolchain.IPSW10, _dl_progress(c, "iOS 10.2.1"), c.cancel)
    if ios7:
        c.sub("ipsw7")
        c.ipsw7 = toolchain.ensure_ipsw(toolchain.IPSW7, _dl_progress(c, "iOS 7.1.2"), c.cancel)
    else:
        c.sub("ipsw6")
        c.ipsw6 = toolchain.ensure_ipsw(toolchain.IPSW6, _dl_progress(c, "iOS 6.1.4"), c.cancel)
    c.ui.set_subs(None, "done")
    if not c.ui.confirm("Ready to erase this phone",
                        "The next steps erase everything on the iPhone SE you plug in. Back it up first if you need anything on it.\n\n"
                        "Use a USB-A to Lightning cable (USB-C to Lightning cables don't work in DFU mode) and keep the phone connected until the very end.",
                        "Erase and continue"):
        raise Cancelled()


def _ensure_tools(c):
    if not c.turdus:
        c.turdus = toolchain.turdus_dir()
        if not c.turdus:
            raise StepError("The tools are missing. Go back to the first step.")
        c.kpf_noop = toolchain.make_kpf_noop(c.turdus)
    c.ipsw15 = c.ipsw15 or toolchain.ipsw_path(toolchain.IPSW15)
    c.ipsw1033 = c.ipsw1033 or toolchain.ipsw_path(toolchain.IPSW1033)
    c.ipsw10 = c.ipsw10 or toolchain.ipsw_path(toolchain.IPSW10)
    c.ipsw6 = c.ipsw6 or toolchain.ipsw_path(toolchain.IPSW6)
    c.ipsw7 = c.ipsw7 or toolchain.ipsw_path(toolchain.IPSW7)


def _restore_and_boot(c, ipsw, skeuse):
    r = restore.Restorer(c)
    c.subs(RESTORE_SUBS)
    r.restore(ipsw, "", final=skeuse)
    r.boot(skeuse=skeuse)
    c.ui.set_subs(None, "done")


def step_ios15(c):
    _ensure_tools(c)
    c.ui.headline("Installing iOS 15.8.8", "About 20 minutes.")
    if core.device_mode() == "normal" and (core.normal_ios_version() or "").startswith("15.8"):
        c.log("The phone already runs iOS 15.8.x; skipping the restore.")
        c.subs([("boot", "Already on iOS 15.8.8")])
        c.ui.set_subs(None, "done")
        return
    subs = [x for x in RESTORE_SUBS if x[0] not in ("blocks", "boot")] + [("boot", "Wait for the phone to start")]
    c.subs(subs)
    restore.Restorer(c).restore(c.ipsw15, "")
    c.sub("boot")  # signed release: it starts by itself
    c.progress(None, "The phone is restarting...")
    t0 = time.time()
    while core.device_mode() != "normal":
        if c.cancel.is_set():
            raise Cancelled()
        if time.time() - t0 > 600:
            raise StepError("The phone did not start after the restore. Unplug it, hold the power button until the logo appears, then try again.")
        time.sleep(2)
    c.ui.set_subs(None, "done")


def step_activate(c):
    c.ui.headline("Set up and activate", "The phone is starting iOS 15.8.8.")
    c.ui.set_progress(None, "")
    c.ui.confirm("Activate your iPhone",
                 "On the phone, finish every setup screen and:\n"
                 "•  Sign in to iCloud. Without it iMessage and FaceTime won't work.\n"
                 "•  Turn off Find My iPhone.\n"
                 "•  Put your SIM in first if you want cellular.\n\n"
                 "Stop at the Home screen.",
                 "I'm at the Home screen")


def step_save(c):
    _ensure_tools(c)
    c.ui.headline("Getting the activation files", "Copying them from the phone.")
    c.subs(SAVE_SUBS)
    if ramdisk.saved():
        if not c.ui.confirm("Activation already saved", "A copy from an earlier run exists. Use it?", "Use it", cancel_label="Save again"):
            c.state.set("rd_done", False)
        else:
            return
    rd = ramdisk.Ramdisk(c)
    r = restore.Restorer(c)
    rd.boot(r)
    try:
        rd.connect()
        found = rd.collect()
    finally:
        rd.reboot()
    c.log("Saved: " + ", ".join(sorted(found)))
    if not found.get("device_private_key"):
        c.log("No separate device key on this phone (not expected on iOS 15).")
    c.sub("rd_back")
    c.ui.say("Almost there", "Activation files saved.")
    c.ui.set_subs(None, "done")


def step_build(c):
    _ensure_tools(c)
    c.ui.headline("Building Skeuse", "This takes a while.")
    ios7 = is_ios7(c.state)
    ready = build.find_built_ipsw_7() if ios7 else build.find_built_ipsw()
    if ready:
        c.skeuse_ipsw = ready
        return
    if ios7 and os.path.exists(IOS7_IPSW) and os.path.exists(IOS7_DATA):
        c.skeuse_ipsw = IOS7_IPSW
        c.log("Using the locally built iOS 7 IPSW.")
        return
    ok, why = build.can_build()
    if not ok:
        path = c.ui.pick_file(
            "Choose a Skeuse IPSW",
            f"{why}\n\nIf you already have a Skeuse IPSW (built elsewhere), choose it here.")
        if not path:
            raise StepError(why)
        c.skeuse_ipsw = path
        return
    c.subs(BUILD_SUBS_7 if ios7 else BUILD_SUBS)
    if ios7:
        c.skeuse_ipsw = build.build_ios7(c.ipsw10, c.ipsw7, c.log, c.sub, c.cancel, _dl_progress(c, "Skeuse"))
    else:
        c.skeuse_ipsw = build.build(c.ipsw10, c.ipsw6, c.log, c.sub, c.cancel, _dl_progress(c, "Skeuse"))
    c.ui.set_subs(None, "done")


def step_ios1033(c):
    _ensure_tools(c)
    c.ui.headline("Preparing iOS 10.3.3", "Required before iOS 10.2.1 so tethered booting works reliably.")
    if not c.ipsw1033 or not os.path.exists(c.ipsw1033):
        c.ipsw1033 = toolchain.ensure_ipsw(toolchain.IPSW1033, _dl_progress(c, "iOS 10.3.3"), c.cancel)
    subs = [x for x in RESTORE_SUBS if x[0] not in ("blocks", "boot")]
    c.subs(subs)
    restore.Restorer(c).restore(c.ipsw1033, "")
    c.ui.set_subs(None, "done")


def step_ios6(c):
    _ensure_tools(c)
    ios7 = is_ios7(c.state)
    c.skeuse_ipsw = c.skeuse_ipsw or (build.find_built_ipsw_7() or IOS7_IPSW if ios7 else build.find_built_ipsw()) or c.state.get("skeuse_ipsw")
    if not c.skeuse_ipsw or not os.path.exists(c.skeuse_ipsw):
        raise StepError("The Skeuse IPSW is missing. Run the build step again.")
    c.state.set("skeuse_ipsw", c.skeuse_ipsw)
    c.ui.headline("Installing iOS 7" if ios7 else "Installing iOS 6", "Keep the phone connected.")
    data_tar = (build.DATA_TAR_7 if os.path.exists(build.DATA_TAR_7) else IOS7_DATA) if ios7 else os.path.join(core.REPO, "work", "flash", "data.tar")
    if not os.path.exists(data_tar):
        raise StepError("work/flash/data.tar is missing. Run the build step again.")
    r = restore.Restorer(c)
    base = [x for x in RESTORE_SUBS if x[0] not in ("blocks", "boot")]
    tail = [x for x in RESTORE_SUBS if x[0] in ("blocks", "boot")]
    var = [("rd_dfu", "Enter DFU mode"), ("rd_boot", "Start the ramdisk"), ("rd_var", "Prepare the data volume")]
    c.subs(base + var + tail)
    if not c.state.get("ios6_restored"):
        r.restore(c.skeuse_ipsw, "", final=True)
        c.state.set("ios6_restored", True)
    if not c.state.get("var_fixed"):
        rd = ramdisk.Ramdisk(c)
        rd.boot(r)
        rd.connect()
        rd.recreate_var(data_tar)
        if not ios7:
            rd.fix_ios6_system()
        rd.reboot()  # clean reboot: a hard reset loses the ramdisk's writes
        c.state.set("var_fixed", True)
        time.sleep(5)
    r.boot(skeuse=True)
    c.ui.set_subs(None, "done")
    c.state.set("ios6_restored", False)
    c.state.set("var_fixed", False)


def _password_dialog(c, ssh):
    while True:
        pw = c.ui.ask_password()  # None = turn SSH off
        if pw is None:
            c.sub("ssh")
            phone.disable_ssh(ssh)
            c.ui.say("SSH is off", "SSH is turned off.")
            return
        try:
            ssh.set_password("root", pw)
            ssh.set_password("mobile", pw)
            return
        except StepError as e:
            c.ui.say("Could not change the password", str(e))


CELLULAR = "/usr/libexec/skeuse-cellular"


def _cellular_option(c, ssh):
    """Offer experimental cellular support (off by default) when the image ships the helper."""
    if c.state.get("cellular_asked"):
        return
    rc, out = ssh.run(f"test -x {CELLULAR} && echo YES")
    if "YES" not in out:
        return
    c.state.set("cellular_asked", True)
    if not c.ui.choice("Experimental cellular support",
                       "Skeuse can try to bring up the modem for network registration, carrier name, signal bars "
                       "and LTE/3G. It is experimental and applies from the next start.\n\n"
                       "Leave it off unless you want to help test it. You can switch it back off later.",
                       [("Leave it off", False), ("Turn it on", True)]):
        return
    rc, out = ssh.run(f"{CELLULAR} enable 2>&1", timeout=60)
    if "enabled" not in out or rc:
        c.ui.say("Cellular support was not turned on", (out.strip() or "The helper reported an error.")[-400:] +
                 "\n\nThe phone was left as it was.")
        return
    c.log("Experimental cellular support enabled for the next boot.")
    c.ui.say("Cellular support is on", "It starts the next time you start Skeuse through this computer. "
             "Restart the phone and use 'Boot my phone' when you are ready.")


def step_finish(c):
    _ensure_tools(c)
    c.ui.headline("Finishing up", "Skeuse is starting for the first time.")
    c.subs(FINISH_SUBS)
    c.sub("wait")
    c.ui.set_progress(None, "Waiting for Skeuse to come up (a few minutes)... If stuck on the checkra1n screen, stop and use 'Boot my phone'.")
    ssh = phone.Ssh().connect(c.cancel, timeout=600, log=c.log)
    hack = c.state.get("mode") == "hack"
    saved = None if hack else ramdisk.saved()
    try:
        phone.park_commcenter(ssh, c.log)
        if hack or saved:
            c.sub("records")
            if hack:
                phone.hacktivate(ssh, c.log)
            else:
                phone.install_records(ssh, saved, c.log)
            c.sub("restart")
            ssh.run("sync; sync")
            try:
                ssh.run("/sbin/reboot", timeout=10)
            except Exception:
                pass
            ssh.close()
            time.sleep(8)
            c.ui.say("Restarting Skeuse", "Put the phone in DFU mode again to start it.")
            restore.Restorer(c).boot(skeuse=True, reuse_blocks=True)
            ssh = phone.Ssh().connect(c.cancel, timeout=600, log=c.log)
            phone.park_commcenter(ssh, c.log)
            if hack:
                phone.hacktivate(ssh, c.log)  # no-op when the patch survived
            elif ssh.get("/var/mobile/Library/FairPlay/iTunes_Control/iTunes/IC-Info.sisv") is None:
                c.log("Activation files were not kept across the restart; installing again.")
                phone.install_records(ssh, saved, c.log)
        if c.state.get("veteris") and not c.state.get("veteris_done"):
            c.sub("apps")
            try:
                debs = phone.fetch_veteris(_dl_progress(c, "Veteris"), c.cancel)
                phone.install_veteris(ssh, debs, c.log)
                c.state.set("veteris_done", True)
            except StepError as e:   # optional: never fail the install over it
                c.ui.say("Veteris was not installed", str(e) + "\n\nSkeuse itself is installed; only Veteris is missing.")
        if c.state.get("enhancements"):
            phone.apply_enhancements(ssh, c.state.get("enhancements"), c.log)
        _cellular_option(c, ssh)
        phone_update.stamp_fresh_install(ssh, build.RELEASE, c.log)
        c.sub("ssh")
        _password_dialog(c, ssh)
    finally:
        ssh.close()
    c.ui.set_subs(None, "done")
    c.state.set("installed_release", build.RELEASE)
    c.state.set("installed", True)


RUNNERS = {"prep": step_prep, "ios15": step_ios15, "activate": step_activate, "save": step_save,
           "build": step_build, "ios1033": step_ios1033, "ios6": step_ios6, "finish": step_finish}


class Pipeline(threading.Thread):
    def __init__(self, ui, state, start):
        super().__init__(daemon=True)
        self.ui, self.state = ui, state
        self.cancel = threading.Event()
        self.ctx = Ctx(ui, state, self.cancel)
        self.start_at = start

    def run(self):
        self.ui.begin_run("install")
        keys = [k for k, _, _ in STEPS]
        i = self.start_at
        try:
            core.require_tethered_usb_support()
            self.ui.set_skipped(skipped(self.state) if i > 0 else set())
            while i < len(keys):
                if keys[i] in skipped(self.state):
                    i += 1
                    continue
                self.ui.set_step(i)
                self.state.set("step", i)
                try:
                    RUNNERS[keys[i]](self.ctx)
                except StepError as e:
                    msg = str(e)
                    self.ui.log(f"STEP ERROR in {keys[i]}: {msg}\n{traceback.format_exc()}")
                    if msg == "USB_PERMISSION":
                        if self.ui.confirm("USB permission needed",
                                           "Linux needs a one-time permission so this app can talk to the phone in DFU mode. "
                                           "Your system will ask for your password.", "Allow"):
                            if not restore.install_udev_rule():
                                self.ui.say("USB permission not installed",
                                            "Could not install the udev rule automatically. Unplug and replug the phone, "
                                            "or run:\n\nsudo sh -c 'echo '\''SUBSYSTEM==\"usb\", ATTR{idVendor}==\"05ac\", MODE=\"0666\", TAG+=\"uaccess\"'\'' "
                                            "> /etc/udev/rules.d/39-skeuse-apple-dfu.rules && udevadm control --reload-rules && udevadm trigger'")
                            continue
                        raise Cancelled()
                    if not self.ui.confirm("Something went wrong", msg, "Try again", cancel_label="Stop"):
                        raise Cancelled()
                    continue
                i += 1
            self.ui.set_step(len(keys))
            self.state.set("step", 0)
            self.ui.finished()
        except Cancelled:
            self.ui.stopped()
        except Exception as e:  # unexpected: show it, keep the log
            self.ui.log("ERROR: " + traceback.format_exc())
            self.ui.fatal(f"{e}")


class BootOnly(Pipeline):
    """Tethered boot of an installed Skeuse (needed after every power-off)."""

    def __init__(self, ui, state):
        super().__init__(ui, state, 0)

    def run(self):
        self.ui.begin_run("boot")
        try:
            core.require_tethered_usb_support()
            c = self.ctx
            self.ui.headline("Starting Skeuse", "Booting the phone.")
            _ensure_tools(c)
            c.subs([s for s in RESTORE_SUBS if s[0] in ("boot",)])
            while True:
                try:
                    restore.Restorer(c).boot(skeuse=True, reuse_blocks=True)
                    break
                except StepError as e:
                    if str(e) == "USB_PERMISSION":
                        if self.ui.confirm("USB permission needed",
                                           "Linux needs a one-time permission so this app can talk to the phone in DFU mode. "
                                           "Your system will ask for your password.", "Allow"):
                            restore.install_udev_rule()
                            continue
                        raise Cancelled()
                    raise
            self.ui.set_subs(None, "done")
            self.ui.finished()
        except Cancelled:
            self.ui.stopped()
        except Exception as e:
            self.ui.log("ERROR: " + traceback.format_exc())
            self.ui.fatal(str(e))


class CheckKey(Pipeline):
    """Read-only ramdisk dump that reports what iServices material the phone has."""

    def __init__(self, ui, state):
        super().__init__(ui, state, 0)

    def run(self):
        self.ui.begin_run("check")
        try:
            core.require_tethered_usb_support()
            c = self.ctx
            self.ui.headline("Checking the phone", "Reading its activation files.")
            _ensure_tools(c)
            c.subs(SAVE_SUBS)
            rd = ramdisk.Ramdisk(c)
            r = restore.Restorer(c)
            rd.boot(r)
            try:
                rd.connect()
                try:
                    found = rd.collect()
                except StepError as e:
                    found = None
                    c.log(f"collect failed: {e}")
            finally:
                rd.reboot()
            c.ui.set_subs(None, "done")
            names = [("ic_info", "IC-Info.sisv"), ("activation_record", "Activation record"), ("device_private_key", "Device key (matches certificate)"),
                     ("mad_ark", "Activation data ark"), ("commcenter", "Baseband identity"), ("factorydata", "Factory data")]
            lines = [f"{'OK     ' if found and found.get(k) else 'MISSING'}  {n}" for k, n in names] if found else ["Nothing usable was found."]
            c.log("Check result:\n" + "\n".join(lines))
            ok = bool(found and found.get("device_private_key"))
            c.ui.say("Device key found" if ok else "Device key not found",
                     "\n".join(lines) + ("\n\niMessage and FaceTime have what they need." if ok else
                     "\n\nWithout the device key iMessage and FaceTime will not work.") + f"\n\nLog: {self.ui.log_path}")
            self.ui.finished_check()
        except Cancelled:
            self.ui.stopped()
        except Exception:
            self.ui.log("ERROR: " + traceback.format_exc())
            self.ui.fatal("The check failed.")


DEBUG_SUBS = [("rd_dfu", "Enter DFU mode"), ("rd_boot", "Start the ramdisk"), ("rd_dump", "Collect logs and system checks")]


def _host_debug_info(state):
    """Collect local host, SkeuseManager, IPSW manifest, and recent host log summary."""
    import glob
    import platform
    import plistlib
    import zipfile
    from . import updater

    lines = [
        f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"Skeuse Manager: {updater.VERSION}",
        f"Target Skeuse Release: {build.RELEASE} (BUILD_REV={build.BUILD_REV}, PURE={build.PURE})",
        f"Host OS: {platform.platform()} ({platform.machine()})",
        f"Python: {platform.python_version()}",
        f"Data dir: {core.DATA}",
    ]
    if core.IS_LINUX:
        try:
            osrel = open("/etc/os-release").read().strip()
            pretty = next((l for l in osrel.splitlines() if l.startswith("PRETTY_NAME=")), "")
            if pretty:
                distro = pretty.split("=", 1)[1].strip('"')
                lines.append(f"Linux Distro: {distro}")
        except OSError:
            pass
        lines.append("udev rules present: " + str([p for p in restore.UDEV_RULE_PATHS if os.path.exists(p)]))
    lines.append("\n--- state.json ---")
    for k in sorted(state.d):
        lines.append(f"  {k}: {state.d[k]}")
    lines.append("\n--- Built IPSW ---")
    if os.path.exists(build.OUT_IPSW):
        rev = open(build.REV_FILE).read().strip() if os.path.exists(build.REV_FILE) else "(no .rev)"
        lines.append(f"  path: {build.OUT_IPSW} ({os.path.getsize(build.OUT_IPSW):,} bytes, rev={rev})")
        try:
            with zipfile.ZipFile(build.OUT_IPSW) as z:
                bm = plistlib.loads(z.read("BuildManifest.plist"))
                for idx, bi in enumerate(bm.get("BuildIdentities", [])):
                    info = bi.get("Info", {})
                    mf = bi.get("Manifest", {})
                    kc = mf.get("KernelCache", {}).get("Info", {}).get("Path")
                    rk = mf.get("RestoreKernelCache", {}).get("Info", {}).get("Path")
                    lines.append(f"  identity[{idx}] {info.get('DeviceClass')} {info.get('RestoreBehavior')}: KernelCache={kc} RestoreKernel={rk}")
        except Exception as e:
            lines.append(f"  BuildManifest inspect error: {e}")
    else:
        lines.append("  (no built IPSW present)")
    lines.append("\n--- Recent SkeuseManager host logs (tail 120 of newest 2) ---")
    host_logs = sorted(
        [p for p in glob.glob(os.path.join(core.LOG_DIR, "*.log"))],
        key=os.path.getmtime,
        reverse=True,
    )[:2]
    for lp in host_logs:
        try:
            tail = open(lp, errors="replace").read().splitlines()[-120:]
            lines.append(f"\n[{os.path.basename(lp)}]\n" + "\n".join(tail))
        except OSError as e:
            lines.append(f"\n[{os.path.basename(lp)}] read error: {e}")
    return "=== HOST & SKEUSE MANAGER INFO ===\n" + "\n".join(lines) + "\n"


class DebugReport(Pipeline):
    """Boot SSH ramdisk, inspect the phone read-only, and save host + phone diagnostics into one shareable file."""

    def __init__(self, ui, state):
        super().__init__(ui, state, 0)

    def run(self):
        self.ui.begin_run("debug")
        try:
            core.require_tethered_usb_support()
            c = self.ctx
            self.ui.headline("Collecting debug report", "Booting into the SSH ramdisk to gather logs (read-only).")
            _ensure_tools(c)
            c.subs(DEBUG_SUBS)
            rd = ramdisk.Ramdisk(c)
            r = restore.Restorer(c)
            while True:
                try:
                    rd.boot(r)
                    break
                except StepError as e:
                    if str(e) == "USB_PERMISSION":
                        if self.ui.confirm("USB permission needed",
                                           "Linux needs a one-time permission so this app can talk to the phone in DFU mode. "
                                           "Your system will ask for your password.", "Allow"):
                            if not restore.install_udev_rule():
                                self.ui.say("USB permission not installed",
                                            "Could not install the udev rule automatically. Unplug and replug the phone, "
                                            "or run:\n\nsudo sh -c 'echo '\''SUBSYSTEM==\"usb\", ATTR{idVendor}==\"05ac\", MODE=\"0666\", TAG+=\"uaccess\"'\'' "
                                            "> /etc/udev/rules.d/39-skeuse-apple-dfu.rules && udevadm control --reload-rules && udevadm trigger'")
                            continue
                        raise Cancelled()
                    raise
            phone_report = ""
            try:
                rd.connect()
                phone_report = rd.collect_debug_report()
            finally:
                rd.reboot()
            host_report = _host_debug_info(self.state)
            os.makedirs(core.LOG_DIR, exist_ok=True)
            out_path = os.path.join(core.LOG_DIR, time.strftime("skeuse-debug-%Y%m%d-%H%M%S.txt"))
            with open(out_path, "w", encoding="utf-8", errors="replace") as f:
                f.write(host_report + "\n" + phone_report)
            c.log(f"Debug report saved: {out_path}")
            self.ui.set_subs(None, "done")
            self.ui.finished_debug(out_path)
        except Cancelled:
            self.ui.stopped()
        except StepError as e:
            self.ui.log(f"DEBUG REPORT ERROR: {e}\n{traceback.format_exc()}")
            self.ui.fatal(str(e))
        except Exception as e:
            self.ui.log("ERROR: " + traceback.format_exc())
            self.ui.fatal(str(e))


class UpdatePhone(Pipeline):
    """In-place Skeuse OS update (rootfs + kernel) over the SSH ramdisk; preserves all user data in /var."""

    def __init__(self, ui, state, release_info=None):
        super().__init__(ui, state, 0)
        self.release_info = release_info

    def run(self):
        self.ui.begin_run("update")
        try:
            core.require_tethered_usb_support()
            c = self.ctx
            ver = self.release_info["version"] if self.release_info else "latest"
            self.ui.headline("Updating Skeuse", f"Updating to {ver} without erasing your apps or data.")
            subs = UPDATE_SUBS if restore.boot_files_ready() else [s for s in UPDATE_SUBS if s[0] != "boot"]
            c.subs(subs)
            while True:
                try:
                    installed_ver = phone_update.update_phone(c, self.release_info)
                    break
                except StepError as e:
                    if str(e) == "USB_PERMISSION":
                        if self.ui.confirm("USB permission needed",
                                           "Linux needs a one-time permission so this app can talk to the phone in DFU mode. "
                                           "Your system will ask for your password.", "Allow"):
                            restore.install_udev_rule()
                            continue
                        raise Cancelled()
                    raise
            self.ui.set_subs(None, "done")
            self.ui.finished_update(installed_ver, booted=restore.boot_files_ready())
        except Cancelled:
            self.ui.stopped()
        except StepError as e:
            self.ui.log(f"UPDATE ERROR: {e}\n{traceback.format_exc()}")
            self.ui.fatal(str(e))
        except Exception as e:
            self.ui.log("ERROR: " + traceback.format_exc())
            self.ui.fatal(str(e))
