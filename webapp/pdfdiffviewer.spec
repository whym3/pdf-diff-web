# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for the standalone Windows build.

Produces dist/PDFDiffViewer.exe: a onefile bundle of the FastAPI app, the
static frontend, and a portable Git tree expected at webapp/git (extract
MinGit or PortableGit there before building; launcher.py adds git/cmd to
PATH at runtime).

Build from the webapp directory:

    python -m PyInstaller pdfdiffviewer.spec --noconfirm
"""

from PyInstaller.utils.hooks import collect_submodules

# uvicorn selects loop/protocol implementations by string at runtime
hiddenimports = collect_submodules("uvicorn") + collect_submodules("onnxruntime") + collect_submodules("tokenizers")

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=[],
    datas=[
        ("static", "static"),
        ("git", "git"),
        ("app/models", "app/models"),
    ],
    hiddenimports=hiddenimports,
    excludes=["tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PDFDiffViewer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)
