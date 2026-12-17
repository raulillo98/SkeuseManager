# Skeuse Manager - build the IPSW without the GUI or a phone (used to test a release): python3 skeuse_installer.py --build-only
import threading
import sys

from . import build, core, toolchain


def build_only():
    cancel = threading.Event()
    log = lambda s: print(s, flush=True)

    ok, reason = build.can_build()
    if not ok:
        print(reason, file=sys.stderr)
        return 1

    def prog(label):
        last = [-1]

        def cb(done, total, rate):
            pct = int(done * 100 / total) if total else 0
            if pct // 10 != last[0]:
                last[0] = pct // 10
                print(f"  {label}: {pct}%  {rate / 1e6:.1f} MB/s", flush=True)
        return cb

    if not toolchain.libs_ready():
        toolchain.install_libs(log, cancel)
    ipsw10 = toolchain.ensure_ipsw(toolchain.IPSW10, prog("iOS 10.2.1"), cancel)
    ipsw6 = toolchain.ensure_ipsw(toolchain.IPSW6, prog("iOS 6.1.4"), cancel)
    out = build.build(ipsw10, ipsw6, log, lambda s: print("== " + s, flush=True), cancel, prog("Skeuse"))
    print("BUILT", out)
