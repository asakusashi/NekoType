# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 跨平台打包配置（macOS .app / Windows 免安装单目录可执行包）
野猫字台（NekoType v0.3.0）— 拼字台 × 修字台
"""
import sys
from pathlib import Path

block_cipher = None
root = Path(SPECPATH)

icon_mac = str(root / "assets" / "NekoType.icns")
icon_win = str(root / "assets" / "NekoType.ico")
if sys.platform == "darwin":
    exe_icon = icon_mac if Path(icon_mac).is_file() else None
else:
    exe_icon = icon_win if Path(icon_win).is_file() else None

datas = [
    (str(root / "nekotype" / "data"), "nekotype/data"),
    (str(root / "nekotype" / "web"), "nekotype/web"),
]

hiddenimports = [
    "nekotype.shell",
    "nekotype.shell.server",
    "nekotype.shell.desktop",
    "nekotype.shared",
    "nekotype.shared.glyph_ops",
    "nekotype.shared.install_guide",
    "nekotype.shared.naming",
    "nekotype.shared.sfnt_check",
    "nekotype.stitch",
    "nekotype.stitch.project",
    "nekotype.repair",
    "nekotype.repair.project",
    "nekotype.repair.items",
    "nekotype.repair.items.ligature_common",
    "nekotype.repair.items.ligature_exclaim",
    "nekotype.repair.items.ligature_continuous",
    "fontTools.ttLib.tables._g_l_y_f",
    "fontTools.ttLib.tables.C_F_F_",
    "fontTools.ttLib.tables.V_O_R_G_",
    "fontTools.ttLib.tables._h_m_t_x",
    "fontTools.ttLib.tables._v_h_e_a",
    "fontTools.ttLib.tables._v_m_t_x",
    "fontTools.ttLib.tables._h_d_m_x",
    "fontTools.ttLib.tables.L_T_S_H_",
    "fontTools.ttLib.tables.G_S_U_B_",
    "fontTools.ttLib.tables.G_P_O_S_",
    "fontTools.ttLib.tables.O_S_2f_2",
    "fontTools.ttLib.tables._c_m_a_p",
    "fontTools.ttLib.tables._n_a_m_e",
    "fontTools.ttLib.tables._h_e_a_d",
    "fontTools.ttLib.tables._h_h_e_a",
    "fontTools.ttLib.tables._m_a_x_p",
    "fontTools.ttLib.tables._p_o_s_t",
    "fontTools.ttLib.tables.DefaultTable",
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
    icon=exe_icon,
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
        icon=icon_mac if Path(icon_mac).is_file() else None,
        bundle_identifier="org.sakurada.nekotype",
        info_plist={
            "CFBundleDisplayName": "野猫字台",
            "CFBundleName": "NekoType",
            "CFBundleShortVersionString": "0.3.0",
            "CFBundleVersion": "0.3.0",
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
