"""
TariffDesk build script.

Usage:
    python build.py              # build for current platform
    python build.py --dmg        # macOS: also create a .dmg installer

Outputs (in dist/):
    macOS:   dist/TariffDesk.app   (and optionally TariffDesk.dmg)
    Windows: dist/TariffDesk/      (folder with TariffDesk.exe inside)
    Linux:   dist/TariffDesk/      (folder with TariffDesk binary inside)
"""

import argparse
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"


def run(cmd: list[str], **kwargs) -> None:
    print(f"\n>>> {' '.join(str(c) for c in cmd)}\n")
    result = subprocess.run(cmd, **kwargs)
    if result.returncode != 0:
        sys.exit(result.returncode)


def check_dependencies() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller not found. Install it with:")
        print("  pip install pyinstaller")
        sys.exit(1)

    try:
        import webview  # noqa: F401
    except ImportError:
        print("pywebview not found. Install UI dependencies with:")
        print("  pip install -r requirements-ui.txt")
        sys.exit(1)


def build() -> None:
    run([
        sys.executable, "-m", "PyInstaller",
        "tariffdesk.spec",
        "--clean",
        "--noconfirm",
    ], cwd=ROOT)


def create_dmg() -> None:
    """Create a macOS .dmg from the .app bundle using hdiutil."""
    app_path = DIST / "TariffDesk.app"
    dmg_path = DIST / "TariffDesk.dmg"

    if not app_path.exists():
        print(f"ERROR: {app_path} not found — run build first.")
        sys.exit(1)

    if dmg_path.exists():
        dmg_path.unlink()

    # Create a temporary staging folder
    staging = DIST / "_dmg_stage"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()
    shutil.copytree(app_path, staging / "TariffDesk.app", symlinks=True)

    # Symlink to /Applications for drag-install UX
    (staging / "Applications").symlink_to("/Applications")

    run([
        "hdiutil", "create",
        "-volname", "TariffDesk",
        "-srcfolder", str(staging),
        "-ov",
        "-format", "UDZO",
        str(dmg_path),
    ])

    shutil.rmtree(staging)
    print(f"\nDMG created: {dmg_path}")


def print_result() -> None:
    system = platform.system()
    print("\n" + "=" * 60)
    print("  BUILD COMPLETE")
    print("=" * 60)

    if system == "Darwin":
        app = DIST / "TariffDesk.app"
        dmg = DIST / "TariffDesk.dmg"
        print(f"  App bundle : {app}")
        if dmg.exists():
            print(f"  Installer  : {dmg}")
        print("\n  To run:  open dist/TariffDesk.app")
        print("  To share: send the .dmg file")
    elif system == "Windows":
        exe = DIST / "TariffDesk" / "TariffDesk.exe"
        print(f"  Executable : {exe}")
        print(f"  Folder     : {DIST / 'TariffDesk'}")
        print("\n  Zip the dist/TariffDesk/ folder to distribute,")
        print("  or run through Inno Setup to create a proper installer.")
    else:
        binary = DIST / "TariffDesk" / "TariffDesk"
        print(f"  Binary     : {binary}")
        print(f"  Folder     : {DIST / 'TariffDesk'}")
        print("\n  Tar the dist/TariffDesk/ folder to distribute,")
        print("  or package as an AppImage for wider compatibility.")

    print("=" * 60 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build TariffDesk desktop app")
    parser.add_argument(
        "--dmg",
        action="store_true",
        help="macOS only: also create a .dmg installer after building",
    )
    args = parser.parse_args()

    if args.dmg and platform.system() != "Darwin":
        print("--dmg is only supported on macOS")
        sys.exit(1)

    check_dependencies()
    build()

    if args.dmg:
        create_dmg()

    print_result()


if __name__ == "__main__":
    main()
