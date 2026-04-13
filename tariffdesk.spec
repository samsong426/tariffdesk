# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for TariffDesk.

Build with:
    python build.py          (recommended — handles platform differences)
    pyinstaller tariffdesk.spec --clean   (manual)
"""

import sys
from pathlib import Path

block_cipher = None

# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

a = Analysis(
    ["run.py"],
    pathex=[str(Path(".").resolve())],
    binaries=[],
    datas=[
        # Bundle the UI static files into app/ui/ inside the package
        ("app/ui", "app/ui"),
    ],
    hiddenimports=[
        # uvicorn — most sub-modules are dynamically imported
        "uvicorn",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "uvicorn.logging",
        # FastAPI / Starlette / Pydantic
        "fastapi",
        "fastapi.staticfiles",
        "fastapi.responses",
        "starlette",
        "starlette.staticfiles",
        "starlette.middleware",
        "starlette.middleware.cors",
        "pydantic",
        "pydantic.deprecated.class_validators",
        # async runtime
        "anyio",
        "anyio._backends._asyncio",
        "anyio._backends._trio",
        # HTTP client used by hts_client
        "httpx",
        "httpcore",
        # multipart (file uploads)
        "multipart",
        "python_multipart",
        # openpyxl (Excel output)
        "openpyxl",
        "openpyxl.cell",
        "openpyxl.styles",
        "openpyxl.utils",
        # PyWebView platform backends — PyInstaller includes only what's available
        "webview",
        "webview.platforms.cocoa",        # macOS
        "webview.platforms.edgechromium", # Windows (WebView2)
        "webview.platforms.winforms",     # Windows fallback
        "webview.platforms.gtk",          # Linux
        "webview.platforms.qt",           # Linux fallback
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "PIL",
        "scipy",
        "sklearn",
        "pytest",
        "IPython",
        "jupyter",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# ---------------------------------------------------------------------------
# Executable
# ---------------------------------------------------------------------------

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TariffDesk",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # no terminal window
    disable_windowed_traceback=False,
    argv_emulation=False,   # macOS: don't handle file-open Apple Events
    target_arch=None,       # None = current machine arch
    codesign_identity=None,
    entitlements_file=None,
    icon=None,              # replace with "assets/icon.icns" (mac) or "assets/icon.ico" (win)
)

# ---------------------------------------------------------------------------
# Collect (onedir bundle — faster startup than onefile)
# ---------------------------------------------------------------------------

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="TariffDesk",
)

# ---------------------------------------------------------------------------
# macOS .app bundle
# ---------------------------------------------------------------------------

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="TariffDesk.app",
        icon=None,  # replace with "assets/icon.icns" once you have an icon
        bundle_identifier="com.tariffdesk.app",
        info_plist={
            "CFBundleName": "TariffDesk",
            "CFBundleDisplayName": "TariffDesk",
            "CFBundleVersion": "0.1.0",
            "CFBundleShortVersionString": "0.1.0",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,  # allow dark mode
            "LSUIElement": False,
        },
    )
