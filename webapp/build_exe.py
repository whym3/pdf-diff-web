"""
Builds a single-file executable of the PDF Diff Viewer with PyInstaller.

Usage (run on the OS you want an executable for — no cross-compiling):

  pip install -r requirements.txt pyinstaller
  python build_exe.py [--bundle-system-git] [--onedir]

Result:
  default (onefile): dist/pdf-diff-viewer          - single file, slower start
                     (it unpacks itself to a temp dir on every launch)
  --onedir:          dist/pdf-diff-viewer/         - folder with the exe plus
                     support files; much faster startup. Ship the whole
                     folder (zip it); users run pdf-diff-viewer(.exe) inside.

Bundling git (enables moved-text detection; without it the app falls
back to difflib and shows moves as delete+add):

  - macOS / Linux:  pass --bundle-system-git to copy the git binary from
    PATH into the bundle.
  - Windows:  MinGit (a minimal portable git) is downloaded automatically
    into vendor/git/ on first build. To skip that, pass --no-git-download;
    to do it offline, extract MinGit-*-64-bit.zip yourself so that
    vendor/git/cmd/git.exe exists.

Anything in vendor/git/ is included automatically.
"""

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR_GIT = os.path.join(HERE, "vendor", "git")
MINGIT_RELEASES_API = "https://api.github.com/repos/git-for-windows/git/releases/latest"


def download_mingit():
    """Downloads the latest MinGit (64-bit) and extracts it to vendor/git."""
    print("downloading MinGit (portable git for Windows) ...")
    with urllib.request.urlopen(MINGIT_RELEASES_API, timeout=30) as r:
        release = json.load(r)
    asset = next(a for a in release["assets"]
                 if a["name"].startswith("MinGit-")
                 and a["name"].endswith("-64-bit.zip")
                 and "busybox" not in a["name"])
    print(f"  {asset['name']} ({asset['size'] // (1024*1024)} MB)")
    with urllib.request.urlopen(asset["browser_download_url"], timeout=300) as r:
        data = r.read()
    os.makedirs(VENDOR_GIT, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(VENDOR_GIT)
    if not os.path.isfile(os.path.join(VENDOR_GIT, "cmd", "git.exe")):
        print("MinGit extraction did not produce cmd/git.exe — aborting.")
        sys.exit(1)
    print(f"  extracted to {VENDOR_GIT}")


def bundle_system_git():
    if os.name == "nt":
        print("On Windows, extract MinGit into vendor/git instead (see docstring).")
        sys.exit(1)
    git_path = None
    if sys.platform == "darwin":
        # /usr/bin/git is an Xcode shim; find the real binary
        try:
            git_path = subprocess.run(["xcrun", "--find", "git"], capture_output=True,
                                      text=True, check=True).stdout.strip()
        except Exception:
            git_path = None
    if not git_path:
        git_path = shutil.which("git")
    if not git_path:
        print("git not found; nothing to bundle.")
        sys.exit(1)
    git_path = os.path.realpath(git_path)
    dest_dir = os.path.join(VENDOR_GIT, "bin")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, "git")
    shutil.copyfile(git_path, dest)   # copyfile: content only, no restricted flags
    os.chmod(dest, 0o755)
    print(f"bundled {git_path} -> {dest}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle-system-git", action="store_true",
                        help="copy the git binary from PATH into the bundle (macOS/Linux)")
    parser.add_argument("--download-mingit", action="store_true",
                        help="force-download MinGit into vendor/git")
    parser.add_argument("--no-git-download", action="store_true",
                        help="on Windows, skip the automatic MinGit download")
    parser.add_argument("--onedir", action="store_true",
                        help="build a folder instead of a single file (much faster startup)")
    args = parser.parse_args()

    if args.bundle_system_git:
        bundle_system_git()
    if args.download_mingit or (
            os.name == "nt" and not os.path.isdir(VENDOR_GIT) and not args.no_git_download):
        download_mingit()

    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir" if args.onedir else "--onefile",
        "--name", "pdf-diff-viewer",
        "--add-data", f"static{sep}static",
        "--collect-submodules", "uvicorn",
        "--collect-all", "pymupdf",
        "--collect-all", "fitz",
    ]
    if os.path.isdir(VENDOR_GIT):
        cmd += ["--add-data", f"vendor/git{sep}git"]
        print("including bundled git from vendor/git")
    else:
        print("NOTE: no vendor/git found — executable will use git from PATH, "
              "or fall back to difflib (no moved-text detection).")
    cmd.append(os.path.join(HERE, "run_local.py"))

    print("+", " ".join(cmd))
    subprocess.run(cmd, cwd=HERE, check=True)
    exe_name = "pdf-diff-viewer" + (".exe" if os.name == "nt" else "")
    if args.onedir:
        print(f"\nDone: {os.path.join(HERE, 'dist', 'pdf-diff-viewer', exe_name)}")
        print("Ship the whole dist/pdf-diff-viewer folder (zip it).")
    else:
        print(f"\nDone: {os.path.join(HERE, 'dist', exe_name)}")


if __name__ == "__main__":
    main()
