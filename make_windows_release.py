"""Build a source ZIP for Windows; Python and third-party tools are not bundled."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import zipfile


ROOT = Path(__file__).resolve().parent
EXCLUDED_DIRS = {".git", "__pycache__", ".venv", "data", "dist", "work"}
WINDOWS_ARCHIVE = "SkeuseManager-Windows-x64.zip"


def files_to_package():
    for path in sorted(ROOT.rglob("*")):
        relative = path.relative_to(ROOT)
        if any(part in EXCLUDED_DIRS for part in relative.parts):
            continue
        if relative.parts[0] == "Skeuse Manager.app":
            continue
        if path.is_file() and not path.is_symlink() and path.suffix not in (".pyc", ".pyo"):
            yield path, relative


def build(output):
    output = Path(output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path, relative in files_to_package():
            info = zipfile.ZipInfo(relative.as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = stat.S_IFREG | stat.S_IMODE(path.stat().st_mode)
            if path.suffix == ".sh":
                mode |= 0o111
            info.external_attr = mode << 16
            archive.writestr(info, path.read_bytes())

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + ".sha256").write_text(
        f"{digest}  {output.name}\n", encoding="ascii"
    )
    print(f"Created {output}")
    print(f"SHA-256: {digest}")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(ROOT / "dist" / WINDOWS_ARCHIVE))
    args = parser.parse_args()
    build(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
