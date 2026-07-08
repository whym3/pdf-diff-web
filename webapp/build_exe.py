"""
Builds a single-file executable of the PDF Diff Viewer with PyInstaller.

Usage (run on the OS you want an executable for — no cross-compiling):

  pip install -r requirements.txt pyinstaller
  python build_exe.py [--bundle-system-git]

Result: dist/pdf-diff-viewer  (dist/pdf-diff-viewer.exe on Windows)

Bundling git (enables moved-text detection; without it the app falls
back to difflib and shows moves as delete+add):

  - macOS / Linux:  pass --bundle-system-git to copy the git binary from
    PATH into the bundle.
  - Windows:  download "MinGit" from https://github.com/git-for-windows/git/releases
    (MinGit-*-64-bit.zip) and extract it into  vendor/git/  so that
    vendor/git/cmd/git.exe exists, then run this script.

Anything in vendor/git/ is included automatically.
"""

import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR_GIT = os.path.join(HERE, "vendor", "git")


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
    args = parser.parse_args()

    if args.bundle_system_git:
        bundle_system_git()

    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile",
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
    exe = os.path.join(HERE, "dist", "pdf-diff-viewer" + (".exe" if os.name == "nt" else ""))
    print(f"\nDone: {exe}")


if __name__ == "__main__":
    main()
