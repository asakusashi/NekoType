"""
共享无状态安装与清缓存指引（install_guide）
"""

from __future__ import annotations

INSTALL_GUIDES: dict[str, dict[str, object]] = {
    "mac": {
        "title": "macOS 安装与清缓存",
        "steps": [
            "先在「字体册（Font Book）」中移除旧版本字体，再双击安装新版字体。",
            "如果 Photoshop 里没生效或字形错乱：在终端运行 `killall fontd`。",
            "完全退出 Photoshop，删除缓存目录 `~/Library/Application Support/Adobe/Adobe Photoshop [版本]/CT Font Cache` 后重启 PS。",
        ],
    },
    "win": {
        "title": "Windows 安装与清缓存",
        "steps": [
            "安装导出的字体文件。如果文件是经 QQ / 微信传来的，先复制到桌面，右键「属性」勾选「解除锁定」。",
            "右键字体文件选择「为所有用户安装」，安装后可核对文件字节数与 SHA-256。",
            "如果 Photoshop 没刷新字体，完全退出 PS 并清理 `%AppData%\\Adobe\\Adobe Photoshop [版本]\\CT Font Cache`。",
        ],
    },
}
