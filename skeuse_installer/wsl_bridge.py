"""Launch the supported Linux app in WSL2 from the native Windows preview."""
import base64
import os
import shlex
import shutil
import subprocess
import tempfile

from . import core
from .core import StepError


_IGNORED_DIRS = {".git", ".venv", "__pycache__", "data", "dist", "outputs", "work", "Skeuse Manager.app"}

_WSLG_PROBE = (
    'printf "KERNEL=%s\\nDISPLAY=%s\\nWAYLAND_DISPLAY=%s\\n" '
    '"$(uname -r)" "${DISPLAY:-}" "${WAYLAND_DISPLAY:-}"'
)

_SYNC_AND_CHECK = r"""
set -eu
if [ -z "${HOME:-}" ] || [ ! -d "$HOME" ]; then
  echo "Ubuntu did not provide a valid home directory. Open Ubuntu and finish its first-run setup, then try again."
  exit 22
fi
project_dir="${HOME%/}/SkeuseManager"
printf 'Using Ubuntu home: <%s>\n' "$HOME"
printf 'Creating project folder: <%s>\n' "$project_dir"
mkdir -pv -- "$project_dir"
cp -a -- "$source_dir"/. "$project_dir"/
find "$project_dir" -type f -name '*.sh' -exec chmod 755 {} +

. /etc/os-release
case "${ID:-}" in
  ubuntu|debian) ;;
  *) echo "Use an Ubuntu or Debian WSL distribution for this Linux toolchain."; exit 21 ;;
esac

missing=""
for command in curl git xxd zip unzip ssh usbmuxd lsusb; do
  if ! command -v "$command" >/dev/null 2>&1; then
    case "$command" in
      ssh) package=openssh-client ;;
      lsusb) package=usbutils ;;
      *) package=$command ;;
    esac
    missing="$missing $package"
  fi
done
if ! command -v python3 >/dev/null 2>&1; then
  missing="$missing python3 python3-tk"
elif ! python3 -c 'import sys,tkinter;sys.exit(0 if (3,9)<=sys.version_info[:2]<=(3,13) else 1)' >/dev/null 2>&1; then
  missing="$missing python3-tk"
fi
if [ -n "$missing" ]; then
  echo "Skeuse Manager is copied to ~/SkeuseManager, but Ubuntu is missing required packages:$missing"
  echo "Run in Ubuntu: sudo apt update && sudo apt install -y $missing"
  exit 20
fi
echo "SKEUSE_WSL_READY"
""".strip()

_LAUNCH_LINUX_APP = 'cd "$HOME/SkeuseManager" && exec ./launch.sh'


def _decode_cli(data):
    if isinstance(data, str):
        return data.replace("\x00", "")
    if not data:
        return ""
    if b"\x00" in data[:16]:  # wsl.exe --list emits UTF-16LE on Windows
        return data.decode("utf-16le", "replace").lstrip("\ufeff").replace("\x00", "")
    return data.decode("utf-8", "replace")


def _run(command, timeout=30):
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as e:
        raise StepError("WSL did not respond in time. Start Ubuntu once, then try again.") from e
    except OSError as e:
        raise StepError(f"Could not start WSL ({e}).") from e
    return result


def _output(result):
    return "\n".join(
        value.strip() for value in (_decode_cli(result.stdout), _decode_cli(result.stderr)) if value.strip()
    )


def _list_distros(wsl):
    result = _run([wsl, "--list", "--quiet"], timeout=30)
    if result.returncode:
        raise StepError("Could not list WSL distributions. Install/update WSL, then try again.\n" + _output(result))
    return [line.strip().lstrip("*").strip() for line in _decode_cli(result.stdout).splitlines() if line.strip()]


def _choose_distro(installed, requested=None):
    requested = (requested or os.environ.get("SKEUSE_WSL_DISTRO") or "").strip()
    if requested:
        for name in installed:
            if name.casefold() == requested.casefold():
                return name
        raise StepError(
            f"WSL distribution '{requested}' is not installed. Installed distributions: "
            + (", ".join(installed) if installed else "none")
            + ". Install Ubuntu with `wsl --install -d Ubuntu` or set SKEUSE_WSL_DISTRO."
        )
    for name in installed:
        if name.casefold() == "ubuntu" or name.casefold().startswith("ubuntu-"):
            return name
    for name in installed:
        if name.casefold() == "debian":
            return name
    raise StepError(
        "WSL2 with Ubuntu is required. Install it with `wsl --install -d Ubuntu`, finish Ubuntu's first-run setup, "
        "then reopen Skeuse Manager."
    )


def _probe_wslg(wsl, distro):
    result = _run([wsl, "-d", distro, "--", "bash", "-lc", _WSLG_PROBE], timeout=60)
    if result.returncode:
        raise StepError("Could not start the WSL distribution. Open Ubuntu once to finish its setup.\n" + _output(result))
    values = {}
    for line in _decode_cli(result.stdout).splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    if "wsl2" not in values.get("KERNEL", "").casefold():
        raise StepError(
            "This Linux distribution is not running on WSL2. Check `wsl --list --verbose`; "
            "if needed, convert Ubuntu with `wsl --set-version Ubuntu 2`."
        )
    if not (values.get("DISPLAY") or values.get("WAYLAND_DISPLAY")):
        raise StepError(
            "WSLg is unavailable, so the Linux window cannot open. Run `wsl --update`, restart WSL with "
            "`wsl --shutdown`, then try again."
        )


def _stage_ignore(_directory, names):
    ignored = {name for name in names if name.casefold() in {item.casefold() for item in _IGNORED_DIRS}}
    ignored.update(name for name in names if name.endswith((".pyc", ".pyo")))
    ignored.update(name for name in names if os.path.islink(os.path.join(_directory, name)))
    return ignored


def _stage_project(source, destination):
    shutil.copytree(source, destination, ignore=_stage_ignore)


def _sync_script(linux_source):
    # Keep the Linux path shell-quoted within the script itself.
    return "source_dir=" + shlex.quote(linux_source) + "\n" + _SYNC_AND_CHECK


def _sync_bootstrap(linux_source):
    # WSL's Windows command-line parser can alter nested quotes in a multiline
    # `bash -c` argument. Base64 keeps that argument to a simple ASCII command;
    # bash then receives the exact script and path after decoding it.
    encoded = base64.b64encode(_sync_script(linux_source).encode("utf-8")).decode("ascii")
    return f"printf %s {encoded} | base64 -d | bash -s"


def launch(distro=None, source=None):
    """Sync the app into the distro's Linux filesystem and start its WSLg GUI."""
    if os.name != "nt":
        raise StepError("The WSL2 launcher must be started from Windows.")
    wsl = shutil.which("wsl.exe") or shutil.which("wsl")
    if not wsl:
        raise StepError("WSL is not installed. In PowerShell, run `wsl --install -d Ubuntu`, then restart Windows if asked.")

    installed = _list_distros(wsl)
    selected = _choose_distro(installed, distro)
    _probe_wslg(wsl, selected)

    source = os.path.abspath(source or core.APP_DIR)
    with tempfile.TemporaryDirectory(prefix="Skeuse Manager WSL ") as temp:
        staged = os.path.join(temp, "source")
        try:
            _stage_project(source, staged)
        except OSError as e:
            raise StepError(f"Could not prepare the WSL copy ({e}).") from e
        converted = _run([wsl, "-d", selected, "--", "wslpath", "-a", staged], timeout=30)
        if converted.returncode:
            raise StepError("Could not map the Windows project folder into WSL.\n" + _output(converted))
        linux_source = _decode_cli(converted.stdout).strip()
        if not linux_source:
            raise StepError("WSL did not return a Linux path for the project folder.")

        sync_command = [wsl, "-d", selected, "--", "bash", "-c", _sync_bootstrap(linux_source)]
        synced = _run(sync_command, timeout=180)
        if synced.returncode == 20:
            raise StepError(_output(synced))
        if synced.returncode:
            raise StepError("Could not copy/check Skeuse Manager inside WSL.\n" + _output(synced))
        if "SKEUSE_WSL_READY" not in _decode_cli(synced.stdout):
            raise StepError("WSL did not confirm that its Linux files and tools are ready.\n" + _output(synced))

    command = [wsl, "-d", selected, "--", "bash", "-lc", _LAUNCH_LINUX_APP]
    try:
        subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except OSError as e:
        raise StepError(f"The WSL copy is ready, but its Linux window could not start ({e}).") from e
