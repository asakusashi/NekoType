"""
pywebview 独立桌面窗口壳（desktop）
- macOS 使用系统原生 WebKit，Windows 使用系统原生 Edge WebView2
- 暴露原生打开/保存文件对话框与「在访达/资源管理器中显示」给前端 JS
- 大体积中文字体直接走本机路径读取，无需经过浏览器上传拷贝
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import threading
from pathlib import Path
from typing import Any

from nekotype import APP_CREDIT, APP_EN_NAME, APP_NAME, APP_VERSION
from nekotype.core.project import FontProject
from nekotype.server import create_server


def _dialog_type(webview_mod: Any, kind: str) -> Any:
    """兼容 pywebview 5.x (OPEN_DIALOG/SAVE_DIALOG) 与 6.x (FileDialog.OPEN/SAVE)。"""
    fd = getattr(webview_mod, "FileDialog", None)
    if fd is not None:
        return fd.OPEN if kind == "open" else fd.SAVE
    return webview_mod.OPEN_DIALOG if kind == "open" else webview_mod.SAVE_DIALOG


def _first_path(result: Any) -> str | None:
    if not result:
        return None
    if isinstance(result, (list, tuple)):
        return str(result[0]) if result else None
    return str(result)


class DesktopBridge:
    """挂接到 window.pywebview.api 的原生能力桥。"""

    def __init__(self, project: FontProject, webview_mod: Any) -> None:
        self._project = project
        self._wv = webview_mod
        self.window: Any = None

    def ping(self) -> dict[str, Any]:
        return {"desktop": True, "platform": platform.system(), "version": APP_VERSION}

    def pick_font(self) -> dict[str, Any]:
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "open"),
            allow_multiple=False,
            file_types=("TrueType 字体 (*.ttf)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            state = self._project.load_font_file(fpath)
            return {"ok": True, "cancelled": False, **state}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def pick_ruler_font(self) -> dict[str, Any]:
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "open"),
            allow_multiple=False,
            file_types=("TrueType 标尺字体 (*.ttf)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            info = self._project.load_custom_ruler(fpath)
            return {"ok": True, "cancelled": False, "ruler": info}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def pick_recipe(self) -> dict[str, Any]:
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "open"),
            allow_multiple=False,
            file_types=("NekoType 配方 (*.json;*.nekotype.json)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            raw = json.loads(Path(fpath).read_text(encoding="utf-8"))
            out = self._project.load_recipe_json(raw)
            return {"ok": True, "cancelled": False, "path": fpath, **out}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def save_ttf(self) -> dict[str, Any]:
        try:
            data, default_name, stats = self._project.export_ttf_bytes()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        init_dir = str(Path(self._project.orig_path).parent) if self._project.orig_path else str(Path.home() / "Desktop")
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "save"),
            directory=init_dir,
            save_filename=default_name,
            file_types=("TrueType 字体 (*.ttf)",),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        out_path = Path(fpath)
        if out_path.suffix.lower() != ".ttf":
            out_path = out_path.with_suffix(".ttf")
        out_path.write_bytes(data)

        recipe_path_str = ""
        if self._project.recipe.get("export", {}).get("include_recipe_file", True):
            rdata, _ = self._project.export_recipe_bytes()
            rpath = out_path.with_suffix(".nekotype.json")
            rpath.write_bytes(rdata)
            recipe_path_str = str(rpath)

        return {
            "ok": True,
            "cancelled": False,
            "ttf_path": str(out_path),
            "recipe_path": recipe_path_str,
            "export_names": stats.get("export_names"),
        }

    def save_recipe(self) -> dict[str, Any]:
        try:
            data, default_name = self._project.export_recipe_bytes()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "save"),
            save_filename=default_name,
            file_types=("NekoType 配方 (*.json)",),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        out_path = Path(fpath)
        if out_path.suffix.lower() != ".json":
            out_path = Path(str(out_path) + ".nekotype.json")
        out_path.write_bytes(data)
        return {"ok": True, "cancelled": False, "path": str(out_path)}

    def save_comparison_svg(self, direction: str = "ttb") -> dict[str, Any]:
        d = "ltr" if direction == "ltr" else "ttb"
        try:
            svg = self._project.export_comparison_svg(direction=d)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        base = (self._project.basic_info or {}).get("family", "font")
        tag = "竖排对比" if d == "ttb" else "横排对比"
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "save"),
            save_filename=f"{base}_{tag}.svg",
            file_types=("SVG 矢量图 (*.svg)",),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        out_path = Path(fpath)
        if out_path.suffix.lower() != ".svg":
            out_path = out_path.with_suffix(".svg")
        out_path.write_text(svg, encoding="utf-8")
        return {"ok": True, "cancelled": False, "path": str(out_path)}

    def reveal_file(self, fpath: str) -> dict[str, Any]:
        p = Path(fpath)
        if not p.exists():
            return {"ok": False, "error": "文件不存在"}
        sys_name = platform.system()
        try:
            if sys_name == "Darwin":
                subprocess.Popen(["open", "-R", str(p)])
            elif sys_name == "Windows":
                subprocess.Popen(["explorer", "/select,", str(p)])
            else:
                subprocess.Popen(["xdg-open", str(p.parent)])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def launch_desktop(open_font: str | None = None, debug: bool = False) -> None:
    import webview

    project = FontProject()
    if open_font:
        project.load_font_file(open_font)

    server = create_server(project, host="127.0.0.1", port=0)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    bridge = DesktopBridge(project, webview)
    title = f"{APP_NAME}（{APP_EN_NAME}）— {APP_CREDIT}"
    window = webview.create_window(
        title=title,
        url=url,
        js_api=bridge,
        width=1380,
        height=880,
        min_size=(1040, 680),
        background_color="#f5f1e8",
        text_select=True,
    )
    bridge.window = window

    try:
        webview.start(debug=debug or os.environ.get("NEKOTYPE_DEBUG") == "1")
    finally:
        server.shutdown()
        server.server_close()
