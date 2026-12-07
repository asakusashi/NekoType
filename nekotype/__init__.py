"""
野猫修字台（NekoType）
汉化字体整修与拼字补字桌面小工具 — 咲良田的野猫汉化组制作
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_NAME = "野猫修字台"
APP_EN_NAME = "NekoType"
APP_VERSION = "0.1.0"
APP_CREDIT = "咲良田的野猫汉化组制作"
APP_TAGLINE = "竖排修复 · 日式标点 · 自由连字 · 拼字补字"


def get_bundle_root() -> Path:
    """兼容源码运行与 PyInstaller 打包后的资源根目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "nekotype"
    return Path(__file__).resolve().parent


def get_data_dir() -> Path:
    return get_bundle_root() / "data"


def get_web_dir() -> Path:
    return get_bundle_root() / "web"
