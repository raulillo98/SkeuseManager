# Skeuse Manager

Set up and boot **[Skeuse](https://github.com/KiwiOnGit/Skeuse)** — legacy iOS versions on hardware that was never meant to run them. Currently supports **iOS 6.1.4** and **iOS 7.1.2** on the **iPhone SE (1st generation)**, with future device support planned.

![Choose an iOS version](docs/picker.png)

## What it does

- **Sets up the phone.** Choose a supported legacy iOS version, download Apple's firmware, apply the Skeuse release, restore the phone, and start it. **Setup erases all data on the phone. Back it up first.**
- **Boots it.** Skeuse starts through the computer (a tethered boot) every time the phone is powered off or restarted. **Boot my phone** reuses files saved during setup and does not erase the phone.
- **Optional apps.** Veteris, an App Store workaround, is downloaded from its author's repository and installed with AppSync Unified.
- **Stays current.** Checks this repository's releases and can update itself automatically. This can be turned off in Settings.

## macOS and Linux

Run `./launch.sh` or open **Skeuse Manager.app** on macOS. The launcher uses system Python when it has Tk; otherwise it downloads a private Python.

You need Python 3.9–3.13 with Tk, a supported device, a USB-A to Lightning cable, about 15 GB free, and an internet connection. Linux also needs `usbmuxd`, `curl`, `git`, `xxd`, `zip`, `unzip`, `ssh`, and `bash`. Linux USB access may need a one-time udev rule; the app asks before attempting to install it.

![Settings](docs/settings.png)

## Windows 11 x64

The native Windows launcher opens the manager interface and settings. The current Windows build cannot restore an iPhone or perform a tethered boot. Its DFU host-tool flow has no supported Windows build; the boundary is enforced before the app downloads firmware or starts a phone operation.

### Install and run

1. Install 64-bit Python 3.12, 3.13, or 3.14 from [Python's Windows downloads](https://www.python.org/downloads/windows/). Python 3.9–3.14 are accepted for the Windows GUI; Python 3.14 is GUI-only in this release. Use an installer with Tcl/Tk; the launcher checks for Tk and 64-bit Python.
2. Extract the project or the Windows ZIP into a folder you can write to, such as Documents. The data and downloads are kept in `%LOCALAPPDATA%\Skeuse Manager`; no administrator access is needed to start the GUI.
3. Double-click `launch_windows.bat`, or run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\launch_windows.ps1` from PowerShell.
4. To check Python, Tk, and the data folder without a device, run `launch_windows.bat --check` or add `--check` to the PowerShell command.

To package the Windows source ZIP from a checkout, run `./make_windows_release.ps1`. It creates `dist/SkeuseManager-Windows-x64.zip` and a SHA-256 file. Python and third-party utilities are not bundled. The script leaves the macOS and Linux launchers and packaging files in place.

Keep the extracted program folder writable if you want to use its in-app updater. The launcher does not elevate itself and does not change Windows execution policy.

### Windows limits

- DFU restore and tethered boot are unavailable in this native Windows build. The official [turdus merula downloads](https://sep.lol/) list macOS and Linux builds, and [Legacy iOS Kit's Windows guidance](https://github.com/LukeZGD/Legacy-iOS-Kit/wiki/How-to-Use) directs Windows users to Linux or macOS.
- Apple's [pymobiledevice3 Windows notes](https://github.com/doronz88/pymobiledevice3/blob/master/docs/installation.md) describe iTunes' Apple Mobile Device Service for normal usbmux connections and libusb for recovery/DFU access. That does not provide the missing turdus/Legacy iOS Kit host tools required by Skeuse Manager.
- Windows recovery/DFU access also depends on a working USB driver stack. This package does not install or replace an Apple, WinUSB, or libusb driver. The GUI itself needs no administrator privileges.

### WSL2 option (experimental)

WSL2 can run the Linux version of the tools. It is an experiment for this project, not verified support for the iPhone SE restore flow.

1. Install WSL2 with Ubuntu and update its kernel: `wsl --install -d Ubuntu`, then `wsl --update`.
2. Install Microsoft's [usbipd-win](https://learn.microsoft.com/windows/wsl/connect-usb), for example with `winget install --interactive --exact dorssel.usbipd-win`.
3. Extract the Windows ZIP within Ubuntu's Linux filesystem. If Windows extracted it to Downloads, replace `<Windows-user>` below with your Windows account folder name, copy the folder into Ubuntu, then install the Linux host utilities and run the launcher:

   ```bash
   mkdir -p ~/SkeuseManager
   cp -R "/mnt/c/Users/<Windows-user>/Downloads/SkeuseManager-Windows-x64/." ~/SkeuseManager/
   cd ~/SkeuseManager
   sudo apt update
   sudo apt install -y curl git xxd zip unzip openssh-client usbmuxd usbutils
   bash ./launch.sh
   ```

   Keep the working copy in Ubuntu's Linux filesystem instead of `/mnt/c`; Linux executable permissions and downloaded tools work more reliably there.
4. With the phone in DFU mode, open an elevated Windows PowerShell for `usbipd list` and `usbipd bind --busid <busid>`. In a regular PowerShell, attach it with `usbipd attach --wsl --busid <busid>`. Then check that Ubuntu can see it with `lsusb`. Microsoft requires administrator rights for the initial bind; the attach command can run as a normal user.
5. The phone disconnects and re-enumerates during restore and boot. USB/IP may need another attach after a mode change. While attached to WSL, Windows cannot use the phone. The device may need Linux udev permissions and `usbmuxd`.

USB/IP forwarding does not guarantee that DFU, exploit timing, restore, or reconnects will work with this phone and these tools. If any stage fails, use a supported macOS or Linux computer. No real device was used to verify this Windows/WSL2 path.

## What gets downloaded

Fetched on first run into `data/` on macOS/Linux, or the user's local application data directory on Windows:

- Skeuse's tools, overlay, and kernel patches from the [Skeuse release](https://github.com/KiwiOnGit/Skeuse/releases).
- Apple firmware (including iOS 15.8.8, iOS 10.2.1, and the selected legacy version).
- `turdus_merula` (`sep.lol`) for restore and tethered boot, and [Legacy iOS Kit](https://github.com/LukeZGD/Legacy-iOS-Kit) (GPLv3), used only for its SSH ramdisk to copy activation files.
- Helper Python libraries and Veteris if selected.

## Notes

- **The initial setup erases the phone. Back up any data you want to keep.**
- **The phone must boot tethered after every shutdown or restart.**
- GPL-2.0-or-later. To cut a macOS/Linux release, bump `VERSION` in `skeuse_installer/updater.py`, run `./make_release.sh`, and attach `skeuse-manager.tar.gz` and its `.sha256` to a GitHub release.
- The Windows source ZIP can be rebuilt with `./make_windows_release.ps1`.

## Credits

- **[KiwiOnGit](https://github.com/KiwiOnGit)** — Maintainer
- **[erhoof](https://github.com/erhoof)** — Contributor (Skeuse PRs #3–#6: iOS 6 FSEvents RPC timeout, `launchd` log mask fix, A9 Metal `IOSurface` alignment, and workqueue QoS/overcommit translation)
- **[TJDownchurch](https://github.com/TJDownchurch)** — Contributor (PR #14: `/bin/launchctl` boot-args gate patch, `sshd` host key generation, and iOS 15 SSH ramdisk `mount_hfs` fix)
