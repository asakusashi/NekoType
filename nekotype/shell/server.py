"""
野猫字台统一本地 HTTP API 与静态资源服务（shell/server）
仅绑定 127.0.0.1，基于 Python 标准库 ThreadingHTTPServer。
严格隔离双台状态：
  - /api/shell/*   : 顶层版本、双台未保存状态、本机字体枚举、安装指南
  - /api/stitch/*  : 拼字台独立端点（仅操作 StitchProject）
  - /api/repair/*  : 修字台独立端点（仅操作 RepairProject）
"""

from __future__ import annotations

import json
import mimetypes
import os
import platform
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from nekotype import APP_CREDIT, APP_EN_NAME, APP_NAME, APP_TAGLINE, APP_VERSION, get_web_dir
from nekotype.repair.project import RepairProject
from nekotype.shared.install_guide import INSTALL_GUIDES
from nekotype.stitch.project import StitchProject

MAX_UPLOAD_BYTES = 120 * 1024 * 1024


def list_system_fonts(query: str = "", limit: int = 80) -> list[dict[str, str]]:
    """列出用户/系统字体目录里的 .ttf / .otf 文件，方便一键载入（绝不上传网络）。"""
    sys_name = platform.system()
    dirs: list[Path] = []
    if sys_name == "Darwin":
        dirs = [Path.home() / "Library" / "Fonts", Path("/Library/Fonts")]
    elif sys_name == "Windows":
        local_app = os.environ.get("LOCALAPATA", os.environ.get("LOCALAPPDATA", ""))
        win_dir = os.environ.get("WINDIR", "C:\\Windows")
        if local_app:
            dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
        dirs.append(Path(win_dir) / "Fonts")
    else:
        dirs = [
            Path.home() / ".local" / "share" / "fonts",
            Path.home() / ".fonts",
            Path("/usr/share/fonts"),
        ]

    q = query.strip().lower()
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for p in entries:
            sfx = p.suffix.lower()
            if not p.is_file() or sfx not in (".ttf", ".otf"):
                continue
            if q and q not in p.name.lower():
                continue
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            size_mb = p.stat().st_size / (1024 * 1024)
            results.append(
                {
                    "name": p.name,
                    "path": key,
                    "format": "OTF" if sfx == ".otf" else "TTF",
                    "folder": "用户字体" if str(d).startswith(str(Path.home())) else "系统字体",
                    "size_mb": f"{size_mb:.1f} MB",
                }
            )
            if len(results) >= limit:
                return results
    return results


def create_server(
    stitch_project: StitchProject,
    repair_project: RepairProject | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
) -> ThreadingHTTPServer:
    web_dir = get_web_dir()
    repair_proj = repair_project if repair_project is not None else RepairProject()

    class NekoHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            if os.environ.get("NEKOTYPE_DEBUG") == "1":
                super().log_message(format, *args)

        def _send_bytes(
            self,
            data: bytes,
            content_type: str,
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(raw, "application/json; charset=utf-8", status=status)

        def _send_error_json(self, msg: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
            self._send_json({"ok": False, "error": msg}, status=status)

        def _read_body(self) -> bytes:
            length_hdr = self.headers.get("Content-Length")
            if not length_hdr:
                return b""
            length = int(length_hdr)
            if length > MAX_UPLOAD_BYTES:
                raise ValueError("字体文件过大（超过 120 MB 上限）。")
            return self.rfile.read(length)

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body()
            if not raw:
                return {}
            val = json.loads(raw.decode("utf-8"))
            if not isinstance(val, dict):
                raise ValueError("请求体必须为 JSON 对象。")
            return val

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            if clean == "favicon.ico":
                self._send_bytes(b"", "image/x-icon", status=HTTPStatus.NO_CONTENT)
                return
            target = (web_dir / clean).resolve()
            if not str(target).startswith(str(web_dir.resolve())) or not target.is_file():
                self._send_error_json("资源不存在", HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                mime = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                mime = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                mime = "text/html; charset=utf-8"
            elif target.suffix == ".svg":
                mime = "image/svg+xml; charset=utf-8"
            self._send_bytes(target.read_bytes(), mime or "application/octet-stream")

        def _read_open_font_args(self) -> tuple[str, Any]:
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                body = self._read_json()
                if body.get("demo"):
                    return ("demo", None)
                if body.get("path"):
                    return ("path", str(body["path"]))
                raise ValueError("请提供本地字体路径或选择示例字体。")
            fname = unquote(self.headers.get("X-Filename", "font.ttf"))
            data = self._read_body()
            if not data:
                raise ValueError("拖入的字体文件为空，请重新选择。")
            return ("bytes", (data, fname))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            try:
                if not path.startswith("/api/"):
                    self._serve_static(path)
                    return

                # ---------- 共享壳层端点 ----------
                if path == "/api/shell/state":
                    include_fonts = qs.get("fonts", ["0"])[0] == "1"
                    q = qs.get("q", [""])[0]
                    payload: dict[str, Any] = {
                        "ok": True,
                        "app_name": APP_NAME,
                        "app_en_name": APP_EN_NAME,
                        "app_version": APP_VERSION,
                        "app_tagline": APP_TAGLINE,
                        "app_credit": APP_CREDIT,
                        "stitch_unsaved": stitch_project.has_unsaved_changes(),
                        "repair_unsaved": repair_proj.has_unsaved_changes(),
                        "install_guide": INSTALL_GUIDES,
                    }
                    if include_fonts or q:
                        payload["system_fonts"] = list_system_fonts(query=q)
                    self._send_json(payload)

                # ---------- 拼字台独立 GET ----------
                elif path == "/api/stitch/state":
                    include_fonts = qs.get("fonts", ["0"])[0] == "1"
                    q = qs.get("q", [""])[0]
                    payload = {"ok": True, **stitch_project.get_state_summary()}
                    if include_fonts or q:
                        payload["system_fonts"] = list_system_fonts(query=q)
                    self._send_json(payload)

                elif path == "/api/stitch/export":
                    kind = qs.get("kind", ["ttf"])[0]
                    if kind == "recipe":
                        data, fname = stitch_project.export_recipe_bytes()
                        hdr = {
                            "Content-Disposition": (
                                f"attachment; filename=\"stitches.json\"; filename*=UTF-8''{quote(fname)}"
                            )
                        }
                        self._send_bytes(data, "application/json; charset=utf-8", extra_headers=hdr)
                    else:
                        rename_flag = qs.get("rename", [""])[0]
                        rename_val = None if rename_flag == "" else (rename_flag == "1")
                        bump_mode = qs.get("bump", [""])[0] or None
                        custom_fam = qs.get("family", [None])[0]
                        data, fname, _stats = stitch_project.export_ttf_bytes(
                            rename_enabled=rename_val,
                            bump_mode=bump_mode,
                            custom_family=custom_fam,
                        )
                        ext = stitch_project.font_format
                        mime = "font/otf" if ext == "otf" else "font/ttf"
                        hdr = {
                            "Content-Disposition": (
                                f"attachment; filename=\"export.{ext}\"; filename*=UTF-8''{quote(fname)}"
                            )
                        }
                        self._send_bytes(data, mime, extra_headers=hdr)
                        stitch_project.mark_exported(fname)

                # ---------- 修字台独立 GET ----------
                elif path == "/api/repair/state":
                    include_fonts = qs.get("fonts", ["0"])[0] == "1"
                    q = qs.get("q", [""])[0]
                    payload = {"ok": True, **repair_proj.get_state()}
                    if include_fonts or q:
                        payload["system_fonts"] = list_system_fonts(query=q)
                    self._send_json(payload)

                elif path == "/api/repair/recommended-plan":
                    self._send_json({"ok": True, "plan": repair_proj.get_recommended_plan()})

                elif path == "/api/repair/export":
                    kind = qs.get("kind", ["font"])[0]
                    if kind == "recipe":
                        txt = repair_proj.export_recipe_json()
                        stem = Path(repair_proj.file_name or "repair").stem
                        fname = f"{stem}.nekorepair.json"
                        hdr = {
                            "Content-Disposition": (
                                f"attachment; filename=\"repair.json\"; filename*=UTF-8''{quote(fname)}"
                            )
                        }
                        self._send_bytes(txt.encode("utf-8"), "application/json; charset=utf-8", extra_headers=hdr)
                    else:
                        data, fname, _rep, _, version, _ = repair_proj.export_snapshot()
                        ext = "otf" if fname.lower().endswith(".otf") else "ttf"
                        mime = "font/otf" if ext == "otf" else "font/ttf"
                        hdr = {
                            "Content-Disposition": (
                                f"attachment; filename=\"repaired.{ext}\"; filename*=UTF-8''{quote(fname)}"
                            )
                        }
                        self._send_bytes(data, mime, extra_headers=hdr)
                        repair_proj.mark_exported(version)

                else:
                    self._send_error_json(f"未知接口：{path}", HTTPStatus.NOT_FOUND)

            except (ValueError, RuntimeError, FileNotFoundError) as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                if os.environ.get("NEKOTYPE_DEBUG") == "1":
                    traceback.print_exc()
                self._send_error_json(f"内部错误：{exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                # ---------- 拼字台独立 POST ----------
                if path == "/api/stitch/font/open":
                    mode, val = self._read_open_font_args()
                    if mode == "demo":
                        state = stitch_project.load_demo_font()
                    elif mode == "path":
                        state = stitch_project.load_font_file(val)
                    else:
                        state = stitch_project.load_font_bytes(val[0], val[1])
                    self._send_json({"ok": True, **state})

                elif path == "/api/stitch/scan":
                    body = self._read_json()
                    res = stitch_project.scan_text(str(body.get("text", "")))
                    self._send_json({"ok": True, "missing": res})

                elif path == "/api/stitch/candidates":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    if len(ch) != 1:
                        raise ValueError("请输入单个需要补齐的汉字。")
                    res = stitch_project.stitch_candidates(ch, ids_override=body.get("ids_override"))
                    self._send_json({"ok": True, **res})

                elif path == "/api/stitch/preview":
                    body = self._read_json()
                    res = stitch_project.stitch_preview(
                        body.get("spec", {}),
                        target_char=str(body.get("char", "")).strip(),
                        sample_text=str(body.get("sample_text", "")),
                        ref_char=str(body.get("ref_char", "")).strip(),
                    )
                    self._send_json({"ok": True, **res})

                elif path == "/api/stitch/contours":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    op = "⿱" if body.get("op") == "⿱" else "⿰"
                    res = stitch_project.stitch_donor_contours(ch, op=op)
                    self._send_json({"ok": True, **res})

                elif path == "/api/stitch/confirm":
                    body = self._read_json()
                    if isinstance(body.get("items"), list):
                        state = stitch_project.confirm_batch(body["items"])
                    else:
                        state = stitch_project.confirm_stitch(str(body.get("char", "")).strip(), body.get("spec", {}))
                    self._send_json({"ok": True, **state})

                elif path == "/api/stitch/undo":
                    body = self._read_json()
                    action = str(body.get("action", "undo"))
                    if action == "undo":
                        state = stitch_project.undo()
                    elif action == "redo":
                        state = stitch_project.redo()
                    elif action == "delete":
                        state = stitch_project.delete_stitch(str(body.get("char", "")).strip())
                    elif action == "import":
                        state = stitch_project.import_recipe_json(body.get("recipe", body))
                    else:
                        raise ValueError(f"未知撤销操作：{action}")
                    self._send_json({"ok": True, **state})

                elif path == "/api/stitch/export":
                    body = self._read_json()
                    action = str(body.get("action", "preview"))
                    if action == "options":
                        exp = stitch_project.update_export_options(body.get("export", body))
                        self._send_json({"ok": True, "export": exp})
                    else:
                        if isinstance(body.get("export"), dict):
                            stitch_project.update_export_options(body["export"])
                        preview = stitch_project.get_export_preview(
                            rename_enabled=body.get("rename_enabled"),
                            bump_mode=body.get("bump_mode"),
                            custom_family=body.get("custom_family_name"),
                            include_credit=body.get("include_credit"),
                        )
                        self._send_json({"ok": True, **preview})

                # ---------- 修字台独立 POST ----------
                elif path == "/api/repair/font/open":
                    mode, val = self._read_open_font_args()
                    if mode == "demo":
                        state = repair_proj.load_demo_font()
                    elif mode == "path":
                        state = repair_proj.load_font_file(val)
                    else:
                        state = repair_proj.load_font_bytes(val[0], val[1])
                    self._send_json({"ok": True, **state})

                elif path == "/api/repair/profile":
                    body = self._read_json()
                    state = repair_proj.set_profile(str(body.get("profile", "standard")))
                    self._send_json({"ok": True, **state})

                elif path == "/api/repair/apply-recommended":
                    body = self._read_json()
                    selected = body.get("selected_ids")
                    if selected is not None and not isinstance(selected, list):
                        raise ValueError("selected_ids 必须为数组。")
                    state = repair_proj.apply_recommended(selected_ids=selected)
                    self._send_json({"ok": True, **state})

                elif path == "/api/repair/tolerance":
                    body = self._read_json()
                    state = repair_proj.set_tolerance(int(body.get("tolerance", 20)))
                    self._send_json({"ok": True, **state})

                elif path == "/api/repair/undo":
                    body = self._read_json()
                    action = str(body.get("action", "undo"))
                    if action == "redo":
                        state = repair_proj.redo()
                    else:
                        state = repair_proj.undo()
                    self._send_json({"ok": True, **state})

                elif path == "/api/repair/reset":
                    state = repair_proj.reset_all_items()
                    self._send_json({"ok": True, **state})

                elif path == "/api/repair/item":
                    body = self._read_json()
                    item_id = str(body.get("item_id", "")).strip()
                    patch = body.get("patch")
                    if not isinstance(patch, dict):
                        raise ValueError("patch 必须为对象。")
                    res = repair_proj.set_item(
                        item_id,
                        patch,
                        auto_enable_deps=bool(body.get("auto_enable_deps", False)),
                    )
                    if res.get("needs_deps"):
                        self._send_json({"ok": True, **res})
                    else:
                        self._send_json({
                            "ok": True,
                            "needs_deps": False,
                            "auto_disabled": res.get("auto_disabled", []),
                            **res["state"],
                        })

                elif path == "/api/repair/favorites":
                    self._read_json()
                    self._send_json({"ok": True, "effects": repair_proj.favorite_effects()})

                elif path == "/api/repair/recall":
                    body = self._read_json()
                    self._send_json({"ok": True, **repair_proj.recall_effects(body.get("effects"))})

                elif path == "/api/repair/restore-verified":
                    self._read_json()
                    self._send_json({"ok": True, **repair_proj.restore_verified()})

                elif path == "/api/repair/build":
                    body = self._read_json()
                    built = repair_proj.build_repaired_bytes(force=bool(body.get("force", False)))
                    self._send_json({"ok": True, **built})

                elif path == "/api/repair/preview":
                    body = self._read_json()
                    text = str(body.get("text", "「你好，世界。」"))
                    direction = "horizontal" if body.get("direction") == "horizontal" else "vertical"
                    feats = body.get("features") if isinstance(body.get("features"), dict) else None
                    hl_id = body.get("highlight_item_id")
                    solo_id = body.get("solo_item_id")
                    prev = repair_proj.preview_text(
                        text=text,
                        direction=direction,
                        features=feats,
                        highlight_item_id=str(hl_id) if hl_id else None,
                        solo_item_id=str(solo_id) if solo_id else None,
                    )
                    self._send_json({"ok": True, **prev})

                elif path == "/api/repair/recipe/import":
                    body = self._read_json()
                    raw_str = body.get("recipe_json")
                    if not isinstance(raw_str, str):
                        raw_str = json.dumps(body.get("recipe", body), ensure_ascii=False)
                    state = repair_proj.import_recipe_json(raw_str)
                    self._send_json({"ok": True, **state})

                else:
                    self._send_error_json(f"未知接口：{path}", HTTPStatus.NOT_FOUND)

            except (ValueError, RuntimeError, FileNotFoundError) as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                if os.environ.get("NEKOTYPE_DEBUG") == "1":
                    traceback.print_exc()
                self._send_error_json(f"内部错误：{exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    server = ThreadingHTTPServer((host, port), NekoHandler)
    server.daemon_threads = True
    return server
