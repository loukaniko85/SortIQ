# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 6.x spec — works for Windows (.exe) and macOS (.app)
# Run:  pyinstaller sortiq.spec
#
# PyInstaller 6.x API changes from 5.x:
#   - PYZ: removed a.zlib_data and cipher= arguments
#   - Analysis: removed cipher=, win_no_prefer_redirects=, win_private_assemblies=
#   - COLLECT: removed a.zipfiles (merged into a.datas)
#   - EXE: cipher= removed
#   - UPX must be disabled for universal2 macOS builds

import sys
from pathlib import Path

IS_MACOS   = sys.platform == "darwin"
IS_WINDOWS = sys.platform == "win32"

# ── Version (single source of truth) ─────────────────────────────────────────
# SPECPATH is set by PyInstaller to the directory containing this spec file.
_spec_dir = Path(SPECPATH) if "SPECPATH" in globals() else Path.cwd()
_version_file = _spec_dir / "VERSION"
try:
    APP_VERSION = _version_file.read_text(encoding="utf-8").strip()
except OSError as exc:
    raise SystemExit(f"ERROR: cannot read {_version_file}: {exc}")
if not APP_VERSION:
    raise SystemExit(f"ERROR: VERSION file is empty: {_version_file}")
# CFBundleVersion must be 1-3 period-separated integers (e.g. 1.4 -> 1.4.0).
BUNDLE_VERSION = APP_VERSION if APP_VERSION.count(".") >= 2 else APP_VERSION + ".0"

# ── Data files ────────────────────────────────────────────────────────────────
datas = []

# App assets (icons)
assets_dir = Path("assets")
if assets_dir.exists():
    for png in assets_dir.glob("*.png"):
        datas.append((str(png), "assets"))
    if Path("assets/sortiq.icns").exists():
        datas.append(("assets/sortiq.icns", "assets"))

# Ship VERSION so main.py can resolve the runtime version in packaged builds.
datas.append((str(_version_file), "."))

# Core Python modules
datas += [("core", "core"), ("api", "api")]

# Qt plugins/data are collected by PyInstaller's own PyQt6 hook. Adding them
# again via collect_data_files() duplicates framework symlinks and breaks the
# macOS .app build (FileExistsError on Versions/Current/...).

# ── Hidden imports ────────────────────────────────────────────────────────────
hiddenimports = [
    "PyQt6.sip",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "PyQt6.QtNetwork",
    "requests",
    "fastapi",
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "pydantic",
    "mutagen",
    "pymediainfo",
    "core.matcher",
    "core.renamer",
    "core.history",
    "core.presets",
    "core.artwork",
    "core.media_info",
    "core.metadata_writer",
    "core.subtitle_fetcher",
]

# ── Analysis ──────────────────────────────────────────────────────────────────
# universal2 (fat arm64+x86_64) is NOT used: pydantic_core and several other
# deps only ship single-arch arm64 wheels, so PyInstaller cannot merge them.
# The macOS artifact is arm64-native and runs on Apple Silicon only; Intel Macs
# cannot run arm64 binaries (Rosetta 2 translates x86_64 for Apple Silicon).

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "test", "unittest"],
    noarchive=False,
)

# PyInstaller 6.x: PYZ takes only a.pure — a.zlib_data and cipher= are gone
pyz = PYZ(a.pure)

# ── macOS .app bundle ─────────────────────────────────────────────────────────
if IS_MACOS:
    icon_file = "assets/sortiq.icns" if Path("assets/sortiq.icns").exists() else None
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="SortIQ",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        icon=icon_file,
    )
    # PyInstaller 6.x: COLLECT no longer takes a.zipfiles
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        upx_exclude=[],
        name="SortIQ",
    )
    app = BUNDLE(
        coll,
        name="SortIQ.app",
        icon=icon_file,
        bundle_identifier="net.sortiq.app",
        version=APP_VERSION,
        info_plist={
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            "LSMinimumSystemVersion": "11.0",
            "CFBundleShortVersionString": APP_VERSION,
            "CFBundleVersion": BUNDLE_VERSION,
            "NSPrincipalClass": "NSApplication",
            "NSAppleScriptEnabled": False,
        },
    )

# ── Windows .exe ──────────────────────────────────────────────────────────────
elif IS_WINDOWS:
    icon_file = "assets\\sortiq.ico" if Path("assets/sortiq.ico").exists() else None
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="SortIQ",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        icon=icon_file,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        upx_exclude=["vcruntime140.dll", "python*.dll", "Qt*.dll"],
        name="SortIQ",
    )

# ── Linux (fallback — normally use AppImage) ──────────────────────────────────
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="SortIQ",
        debug=False,
        strip=False,
        upx=True,
        console=False,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        name="SortIQ",
    )
