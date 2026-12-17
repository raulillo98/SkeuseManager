#!/usr/bin/env python3
"""Skeuse Manager: put iOS 6 on an iPhone SE. The GUI needs Python 3.9+ with Tk."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    if "--wsl" in sys.argv[1:]:  # use the Linux phone-operation flow from a Windows checkout
        from skeuse_installer import core, wsl_bridge
        try:
            wsl_bridge.launch()
        except core.StepError as e:
            print(f"Could not start Skeuse Manager in WSL2: {e}", file=sys.stderr)
            return 1
        print("Skeuse Manager is starting in WSL2/WSLg.")
        return 0
    if "--check" in sys.argv[1:]:  # offline startup smoke check; never connects to a phone
        try:
            import tkinter
            from skeuse_installer import core
            max_python = (3, 14) if core.IS_WINDOWS else (3, 13)
            if not ((3, 9) <= sys.version_info[:2] <= max_python) or tkinter.TkVersion < 8.6:
                raise RuntimeError(f"Use Python 3.9–{max_python[1]} with Tk 8.6 or newer.")
        except Exception as e:
            print(f"Skeuse Manager startup check failed: {e}", file=sys.stderr)
            return 1
        print(f"Skeuse Manager startup OK (Python {sys.version.split()[0]}, Tk {tkinter.TkVersion}, data: {core.DATA})")
        return 0
    if "--build-only" in sys.argv:  # headless: download everything and build the IPSW, no phone needed
        from skeuse_installer import headless
        return headless.build_only()
    try:
        import tkinter  # noqa: F401
    except ImportError:
        sys.exit("Skeuse Manager needs Python with Tk. Run ./launch.sh, which fetches a suitable Python if yours has none.")
    from skeuse_installer import core, gui
    gui.App(core.State()).mainloop()


if __name__ == "__main__":
    raise SystemExit(main())
