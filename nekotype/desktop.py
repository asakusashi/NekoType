"""
pywebview 独立桌面窗口壳（desktop）
- macOS 使用系统原生 WebKit，Windows 使用系统原生 Edge WebView2
- 暴露原生打开/保存对话框与「在访达/资源管理器中显示」
- 严禁覆盖原字体文件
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
            file_types=("字体文件 (*.ttf;*.otf)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            state = self._project.load_font_file(fpath)
            return {"ok": True, "cancelled": False, **state}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def pick_recipe(self) -> dict[str, Any]:
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "open"),
            allow_multiple=False,
            file_types=("NekoType 拼字记录 (*.json;*.nekotype.json)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            raw = json.loads(Path(fpath).read_text(encoding="utf-8"))
            out = self._project.import_recipe_json(raw)
            return {"ok": True, "cancelled": False, "path": fpath, **out}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def save_ttf(self, options: dict[str, Any] | None = None) -> dict[str, Any]:
        opts = options or {}
        if isinstance(opts, dict) and opts:
            self._project.update_export_options(opts)
        try:
            data, default_name, stats = self._project.export_ttf_bytes(
                rename_enabled=opts.get("rename_enabled"),
                bump_mode=opts.get("bump_mode"),
                custom_family=opts.get("custom_family_name"),
                include_credit=opts.get("include_credit"),
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        init_dir = str(Path(self._project.orig_path).parent) if self._project.orig_path else str(Path.home() / "Desktop")
        if not Path(init_dir).is_dir() or not os.access(init_dir, os.W_OK):
            init_dir = str(Path.home() / "Desktop")

        ext = self._project.font_format
        filter_label = "OpenType 字体 (*.otf)" if ext == "otf" else "TrueType 字体 (*.ttf)"
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "save"),
            directory=init_dir,
            save_filename=default_name,
            file_types=(filter_label,),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}

        out_path = Path(fpath)
        if out_path.suffix.lower() != f".{ext}":
            out_path = out_path.with_suffix(f".{ext}")

        # 永不覆盖原字体文件
        if self._project.orig_path:
            orig_resolved = Path(self._project.orig_path).resolve()
            if out_path.resolve() == orig_resolved:
                return {
                    "ok": False,
                    "cancelled": False,
                    "error": "为保护原字体不被损坏，NekoType 禁止覆盖原文件，请换一个文件名保存。",
                }

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(data)
            if not out_path.is_file() or out_path.stat().st_size != len(data):
                return {
                    "ok": False,
                    "cancelled": False,
                    "error": f"文件写入校验失败（磁盘文件不存在或大小不一致）：{out_path}",
                }
        except OSError as exc:
            return {
                "ok": False,
                "cancelled": False,
                "error": f"无法写入文件到「{out_path}」（{exc}）。建议换存到桌面或下载文件夹。",
            }

        recipe_path_str = ""
        if self._project.recipe.get("export", {}).get("include_recipe_file", True):
            try:
                rdata, _ = self._project.export_recipe_bytes()
                rpath = out_path.with_suffix(".nekotype.json")
                rpath.write_bytes(rdata)
                recipe_path_str = str(rpath)
            except OSError:
                recipe_path_str = ""

        self._project.mark_exported(str(out_path))

        return {
            **stats,
            "ok": True,
            "cancelled": False,
            "ttf_path": str(out_path),
            "recipe_path": recipe_path_str,
            "file_name": out_path.name,
        }

    def save_recipe(self) -> dict[str, Any]:
        try:
            data, default_name = self._project.export_recipe_bytes()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "save"),
            save_filename=default_name,
            file_types=("NekoType 拼字记录 (*.json)",),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        out_path = Path(fpath)
        if out_path.suffix.lower() != ".json":
            out_path = Path(str(out_path) + ".nekotype.json")
        out_path.write_bytes(data)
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
    zh_localization = {
        "global.quit": "仍然退出",
        "global.cancel": "返回保存",
        "global.quitConfirmation": "当前还有尚未导出的拼字修改，确定要直接退出吗？",
        "global.saveFile": "保存导出的 TTF 字体文件",
    }
    window = webview.create_window(
        title=title,
        url=url,
        js_api=bridge,
        width=1420,
        height=900,
        min_size=(1060, 680),
        background_color="#f5f1e8",
        text_select=True,
        confirm_close=False,
        localization=zh_localization,
    )
    bridge.window = window

    def on_closing() -> bool:
        if project.has_unsaved_changes():
            count = len(project.recipe.get("stitches", {}))
            msg = f"当前还有 {count} 个已拼字尚未导出为 TTF 字体文件（仅确认拼字不会自动保存字体）。确定要直接退出吗？"
            loc = getattr(window, "localization", None)
            if isinstance(loc, dict):
                loc["global.quitConfirmation"] = msg
            elif isinstance(getattr(window, "localization_override", None), dict):
                window.localization_override["global.quitConfirmation"] = msg
            window.confirm_close = True
        else:
            window.confirm_close = False
        return True

    window.events.closing += on_closing

    try:
        webview.start(debug=debug or os.environ.get("NEKOTYPE_DEBUG") == "1")
    finally:
        server.shutdown()
        server.server_close()
