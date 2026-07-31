# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path


project_root = Path(SPECPATH).resolve()
source_root = project_root / "src"
entry_point = project_root / "packaging" / "launcher.py"
icon_path = project_root / "assets" / "cmmm_printer_studio.ico"
version_path = project_root / "packaging" / "windows_version_info.txt"

if not icon_path.is_file():
    raise SystemExit(
        "Application icon is missing. Run: "
        "python tools\\generate_icon.py"
    )

a = Analysis(
    [str(entry_point)],
    pathex=[str(source_root)],
    binaries=[],
    datas=[(str(icon_path), "assets")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CMMM Printer Studio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_path),
    version=str(version_path),
    uac_admin=False,
    uac_uiaccess=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="CMMM Printer Studio",
)
