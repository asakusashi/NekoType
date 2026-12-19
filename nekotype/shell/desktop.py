"""
pywebview 独立桌面窗口壳（shell/desktop）
- macOS 使用系统原生 WebKit，Windows 使用系统原生 Edge WebView2
- 同时持有隔离的 StitchProject 与 RepairProject，为两台提供各自独立的文件对话桥
- 严禁覆盖原字体文件；退出前同时检查拼字台与修字台的未保存状态
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from nekotype import APP_CREDIT, APP_EN_NAME, APP_NAME, APP_VERSION
from nekotype.repair.project import RepairProject
from nekotype.shell.server import create_server
from nekotype.stitch.project import StitchProject


__all__ = ["DesktopBridge", "build_quit_confirm_message", "launch_desktop"]


def build_quit_confirm_message(stitch_proj: StitchProject, repair_proj: RepairProject) -> str | None:
    """检查双台未保存/已打开字体状态，返回彻底退出前提示文案；均干净时返回 None。"""
    unsaved_parts: list[str] = []
    if stitch_proj.has_unsaved_changes():
        cnt = len(stitch_proj.recipe.get("stitches", {}))
        unsaved_parts.append(f"拼字台有 {cnt} 个已拼字尚未导出")
    if repair_proj.has_unsaved_changes():
        unsaved_parts.append("修字台有已启用的修复项尚未导出")
    if unsaved_parts:
        return f"{'，且'.join(unsaved_parts)}。确定要彻底退出野猫字台吗？"

    opened_fonts: list[str] = []
    if stitch_proj.orig_bytes is not None:
        name = (stitch_proj.basic_info or {}).get("file_name") or (
            Path(stitch_proj.orig_path).name if stitch_proj.orig_path else "当前字体"
        )
        opened_fonts.append(f"拼字台「{name}」")
    if repair_proj.orig_bytes is not None:
        name = repair_proj.file_name or (
            Path(repair_proj.orig_path).name if repair_proj.orig_path else "当前字体"
        )
        opened_fonts.append(f"修字台「{name}」")
    if opened_fonts:
        return f"当前已打开{'、'.join(opened_fonts)}，尚未保存或导出，退出后工作区将清空。确定要彻底退出野猫字台吗？"

    return None


def _install_macos_app_hooks(
    window: Any,
    stitch_proj: StitchProject,
    repair_proj: RepairProject,
    quit_state: dict[str, bool],
) -> None:
    """安装 macOS 原生窗口/应用生命周期钩子：
    - Cmd+W / 红叉仅隐藏窗口，点击 Dock 图标重新显示
    - Cmd+Q 与菜单栏退出走标准 terminate 流程并在彻底关闭前提示已打开字体/未保存修改
    """
    import AppKit
    import objc
    import webview.platforms.cocoa as cocoa

    def _restore_window() -> None:
        try:
            window.show()
            inst = cocoa.BrowserView.instances.get(window.uid)
            if inst is not None and inst.window is not None:
                inst.window.makeKeyAndOrderFront_(None)
            cocoa.BrowserView.app.activateIgnoringOtherApps_(True)
        except Exception:
            pass

    orig_key_down = cocoa.BrowserView.WebKitHost.keyDown_

    def _patched_key_down(self_wk: Any, event: Any) -> None:
        try:
            flags = event.modifierFlags()
            cmd_mask = getattr(AppKit, "NSEventModifierFlagCommand", getattr(AppKit, "NSCommandKeyMask", 1 << 20))
            if (flags & cmd_mask) and event.characters() == "q":
                cocoa.BrowserView.app.terminate_(None)
                return
        except Exception:
            pass
        orig_key_down(self_wk, event)

    cocoa.BrowserView.WebKitHost.keyDown_ = _patched_key_down

    def _app_should_terminate(self_app: Any, app: Any) -> int:
        msg = build_quit_confirm_message(stitch_proj, repair_proj)
        if msg:
            _restore_window()
            confirmed = cocoa.BrowserView.display_confirmation_dialog("仍然退出", "返回保存", msg)
            if not confirmed:
                return int(getattr(AppKit, "NSTerminateCancel", 0))
        quit_state["quitting"] = True
        return int(getattr(AppKit, "NSTerminateNow", 1))

    cocoa.BrowserView.AppDelegate.applicationShouldTerminate_ = _app_should_terminate

    def _app_should_reopen(self_app: Any, app: Any, has_visible: bool) -> bool:
        if not has_visible:
            _restore_window()
        return True

    cocoa.BrowserView.AppDelegate.applicationShouldHandleReopen_hasVisibleWindows_ = objc.selector(
        _app_should_reopen,
        selector=b"applicationShouldHandleReopen:hasVisibleWindows:",
        signature=b"Z@:@Z",
    )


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


def _write_checked(path: Path, data: bytes) -> None:
    """Verify the complete temporary copy before replacing a chosen destination."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
        temporary = Path(fh.name)
    try:
        temporary.write_bytes(data)
        if temporary.read_bytes() != data:
            raise OSError("文件读回不一致")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class DesktopBridge:
    """挂接到 window.pywebview.api 的原生能力桥（双台方法各自隔离）。"""

    def __init__(
        self,
        stitch_project: StitchProject,
        repair_project: RepairProject,
        webview_mod: Any,
    ) -> None:
        self._stitch = stitch_project
        self._repair = repair_project
        self._wv = webview_mod
        self.window: Any = None

    def repair_favorites(self, save=False):
        path = Path.home() / ".nekotype" / "effects.json"
        if save:
            effects = self._repair.favorite_effects()
            if effects:
                path.parent.mkdir(parents=True, exist_ok=True)
                _write_checked(path, json.dumps(effects).encode("utf-8"))
            return effects
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def ping(self) -> dict[str, Any]:
        return {"desktop": True, "platform": platform.system(), "version": APP_VERSION}

    # ---------- 拼字台原生桥 ----------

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
            state = self._stitch.load_font_file(fpath)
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
            out = self._stitch.import_recipe_json(raw)
            return {"ok": True, "cancelled": False, "path": fpath, **out}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def save_ttf(self, options: dict[str, Any] | None = None) -> dict[str, Any]:
        opts = options or {}
        if isinstance(opts, dict) and opts:
            self._stitch.update_export_options(opts)
        try:
            data, default_name, stats = self._stitch.export_ttf_bytes(
                rename_enabled=opts.get("rename_enabled"),
                bump_mode=opts.get("bump_mode"),
                custom_family=opts.get("custom_family_name"),
                include_credit=opts.get("include_credit"),
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        init_dir = str(Path(self._stitch.orig_path).parent) if self._stitch.orig_path else str(Path.home() / "Desktop")
        if not Path(init_dir).is_dir() or not os.access(init_dir, os.W_OK):
            init_dir = str(Path.home() / "Desktop")

        ext = self._stitch.font_format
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

        if self._stitch.orig_path and out_path.resolve() == Path(self._stitch.orig_path).resolve():
            return {
                "ok": False,
                "cancelled": False,
                "error": "为保护原字体不被损坏，野猫字台禁止覆盖原文件，请换一个文件名保存。",
            }

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(data)
            if not out_path.is_file() or out_path.stat().st_size != len(data):
                return {"ok": False, "cancelled": False, "error": f"文件写入校验失败：{out_path}"}
        except OSError as exc:
            return {"ok": False, "cancelled": False, "error": f"无法写入文件到「{out_path}」（{exc}）"}

        recipe_path_str = ""
        if self._stitch.recipe.get("export", {}).get("include_recipe_file", True):
            try:
                rdata, _ = self._stitch.export_recipe_bytes()
                rpath = out_path.with_suffix(".nekotype.json")
                rpath.write_bytes(rdata)
                recipe_path_str = str(rpath)
            except OSError:
                recipe_path_str = ""

        self._stitch.mark_exported(str(out_path))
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
            data, default_name = self._stitch.export_recipe_bytes()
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

    # ---------- 修字台原生桥 ----------

    def repair_pick_font(self) -> dict[str, Any]:
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "open"),
            allow_multiple=False,
            file_types=("字体文件 (*.ttf;*.otf)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            state = self._repair.load_font_file(fpath)
            return {"ok": True, "cancelled": False, **state}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def repair_pick_recipe(self) -> dict[str, Any]:
        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "open"),
            allow_multiple=False,
            file_types=("修字台配方 (*.json;*.nekorepair.json)", "所有文件 (*.*)"),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        try:
            raw_txt = Path(fpath).read_text(encoding="utf-8")
            state = self._repair.import_recipe_json(raw_txt)
            return {"ok": True, "cancelled": False, "path": fpath, **state}
        except Exception as exc:
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def repair_save_font(self, include_recipe: bool = True) -> dict[str, Any]:
        try:
            data, default_name, report, recipe, version, source = self._repair.export_snapshot()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        init_dir = str(Path(source).parent) if source else str(Path.home() / "Desktop")
        if not Path(init_dir).is_dir() or not os.access(init_dir, os.W_OK):
            init_dir = str(Path.home() / "Desktop")

        ext = "otf" if default_name.lower().endswith(".otf") else "ttf"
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

        if source and out_path.resolve() == Path(source).resolve():
            return {
                "ok": False,
                "cancelled": False,
                "error": "为保护原字体不被损坏，野猫字台禁止覆盖原文件，请换一个文件名保存。",
            }

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            _write_checked(out_path, data)
            if not out_path.is_file() or out_path.stat().st_size != len(data):
                return {"ok": False, "cancelled": False, "error": f"文件写入校验失败：{out_path}"}
        except OSError as exc:
            return {"ok": False, "cancelled": False, "error": f"无法写入文件到「{out_path}」（{exc}）"}

        recipe_path_str = ""
        if include_recipe:
            try:
                rjson = recipe
                rpath = out_path.with_suffix(".nekorepair.json")
                _write_checked(rpath, rjson.encode("utf-8"))
                recipe_path_str = str(rpath)
            except OSError:
                recipe_path_str = ""

        self._repair.mark_exported(version)
        return {
            "ok": True,
            "cancelled": False,
            "font_path": str(out_path),
            "recipe_path": recipe_path_str,
            "file_name": out_path.name,
            "report": report,
        }

    def repair_save_recipe(self) -> dict[str, Any]:
        try:
            rjson = self._repair.export_recipe_json()
            stem = Path(self._repair.file_name or "repair").stem
            default_name = f"{stem}.nekorepair.json"
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        res = self.window.create_file_dialog(
            _dialog_type(self._wv, "save"),
            save_filename=default_name,
            file_types=("修字台配方 (*.json;*.nekorepair.json)",),
        )
        fpath = _first_path(res)
        if not fpath:
            return {"cancelled": True}
        out_path = Path(fpath)
        if out_path.suffix.lower() != ".json":
            out_path = Path(str(out_path) + ".nekorepair.json")
        out_path.write_text(rjson, encoding="utf-8")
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

    stitch_proj = StitchProject()
    repair_proj = RepairProject()
    if open_font:
        stitch_proj.load_font_file(open_font)
        repair_proj.load_font_file(open_font)

    server = create_server(stitch_proj, repair_proj, host="127.0.0.1", port=0)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    bridge = DesktopBridge(stitch_proj, repair_proj, webview)
    title = f"{APP_NAME}（{APP_EN_NAME}）— {APP_CREDIT}"
    zh_localization = {
        "global.quit": "仍然退出",
        "global.cancel": "返回保存",
        "global.quitConfirmation": "当前还有尚未导出的字体修改，确定要直接退出吗？",
        "global.saveFile": "保存导出的字体文件",
    }
    window = webview.create_window(
        title=title,
        url=url,
        js_api=bridge,
        width=1440,
        height=920,
        min_size=(1100, 700),
        background_color="#f5f1e8",
        text_select=True,
        confirm_close=False,
        localization=zh_localization,
    )
    bridge.window = window

    is_macos = platform.system() == "Darwin"
    quit_state = {"quitting": False}

    if is_macos:
        _install_macos_app_hooks(window, stitch_proj, repair_proj, quit_state)

    def on_closing() -> bool:
        if is_macos and not quit_state["quitting"]:
            # macOS 下 Command+W 或关闭按钮仅隐藏窗口，保持后台与工作区不退出
            try:
                window.hide()
            except Exception:
                pass
            return False

        msg = build_quit_confirm_message(stitch_proj, repair_proj)
        if msg:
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
