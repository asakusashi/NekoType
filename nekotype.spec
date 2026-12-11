# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 跨平台打包配置（macOS .app / Windows 免安装单目录可执行包）
野猫拼字台（NekoType）— 咲良田的野猫汉化组制作
"""
import sys
from pathlib import Path

block_cipher = None
root = Path(SPECPATH)

datas = [
    (str(root / "nekotype" / "data"), "nekotype/data"),
    (str(root / "nekotype" / "web"), "nekotype/web"),
]

hiddenimports = [
    "fontTools.ttLib.tables._g_l_y_f",
    "fontTools.ttLib.tables.C_F_F_",
    "fontTools.ttLib.tables.V_O_R_G_",
    "fontTools.ttLib.tables._h_m_t_x",
    "fontTools.ttLib.tables._v_h_e_a",
    "fontTools.ttLib.tables._v_m_t_x",
    "fontTools.ttLib.tables._h_d_m_x",
    "fontTools.ttLib.tables.L_T_S_H_",
    "pathops",
    "webview",
]

if sys.platform == "darwin":
    hiddenimports += ["webview.platforms.cocoa"]
elif sys.platform == "win32":
    hiddenimports += ["webview.platforms.edgechromium", "clr"]

a = Analysis(
    [str(root / "run_nekotype.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "scipy", "PIL", "uharfbuzz"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NekoType",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="NekoType",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="NekoType.app",
        icon=None,
        bundle_identifier="org.sakurada.nekotype",
        info_plist={
            "CFBundleDisplayName": "野猫拼字台",
            "CFBundleName": "NekoType",
            "CFBundleShortVersionString": "0.2.0",
            "CFBundleVersion": "0.2.0",
            "NSHighResolutionCapable": True,
            "CFBundleDocumentTypes": [
                {
                    "CFBundleTypeName": "TrueType / OpenType Font",
                    "CFBundleTypeExtensions": ["ttf", "otf"],
                    "CFBundleTypeRole": "Editor",
                }
            ],
        },
    )
