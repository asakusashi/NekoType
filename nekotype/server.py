"""
零框架本地 HTTP API 与静态资源服务（server）
仅绑定 127.0.0.1，基于 Python 标准库 ThreadingHTTPServer，零第三方 Web 框架依赖。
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

from nekotype import get_web_dir
from nekotype.core.project import FontProject

MAX_UPLOAD_BYTES = 120 * 1024 * 1024  # 单个字体上传上限 120 MB


def list_system_ttf_fonts(query: str = "", limit: int = 80) -> list[dict[str, str]]:
    """列出用户/系统字体目录里的 .ttf 文件，方便一键载入（绝不上传网络）。"""
    sys_name = platform.system()
    dirs: list[Path] = []
    if sys_name == "Darwin":
        dirs = [
            Path.home() / "Library" / "Fonts",
            Path("/Library/Fonts"),
        ]
    elif sys_name == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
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
            if not p.is_file():
                continue
            if p.suffix.lower() != ".ttf":
                continue
            if q and q not in p.name.lower():
                continue
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            size_mb = p.stat().st_size / (1024 * 1024)
            results.append({
                "name": p.name,
                "path": key,
                "folder": "用户字体" if str(d).startswith(str(Path.home())) else "系统字体",
                "size_mb": f"{size_mb:.1f} MB",
            })
            if len(results) >= limit:
                return results
    return results


def create_server(project: FontProject, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    web_dir = get_web_dir()

    class NekoHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # 保持桌面端控制台安静；可通过 NEKOTYPE_DEBUG=1 开启请求日志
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
                raise ValueError("文件过大（超过 120 MB 限制）。")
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

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            try:
                if not path.startswith("/api/"):
                    self._serve_static(path)
                    return

                if path == "/api/state":
                    self._send_json({"ok": True, **project.get_state_summary()})
                elif path == "/api/system-fonts":
                    q = qs.get("q", [""])[0]
                    self._send_json({"ok": True, "fonts": list_system_ttf_fonts(query=q)})
                elif path == "/api/audit":
                    self._send_json({"ok": True, **project.get_audit_report()})
                elif path == "/api/punctuation":
                    mode = qs.get("mode", ["v"])[0]
                    mode = "h" if mode == "h" else "v"
                    self._send_json({"ok": True, **project.get_punctuation_grid(mode=mode)})
                elif path == "/api/ligatures":
                    self._send_json({"ok": True, **project.get_ligatures_preview()})
                elif path == "/api/export/ttf":
                    data, fname, _stats = project.export_ttf_bytes()
                    hdr = {"Content-Disposition": f"attachment; filename=\"export.ttf\"; filename*=UTF-8''{quote(fname)}"}
                    self._send_bytes(data, "font/ttf", extra_headers=hdr)
                elif path == "/api/export/recipe":
                    data, fname = project.export_recipe_bytes()
                    hdr = {"Content-Disposition": f"attachment; filename=\"recipe.json\"; filename*=UTF-8''{quote(fname)}"}
                    self._send_bytes(data, "application/json; charset=utf-8", extra_headers=hdr)
                elif path == "/api/export/comparison":
                    direction = "ltr" if qs.get("direction", ["ttb"])[0] == "ltr" else "ttb"
                    svg = project.export_comparison_svg(direction=direction)
                    hdr = {}
                    if qs.get("download", ["0"])[0] == "1":
                        base = (project.basic_info or {}).get("family", "font")
                        tag = "竖排对比" if direction == "ttb" else "横排对比"
                        fn = f"{base}_{tag}.svg"
                        hdr["Content-Disposition"] = f"attachment; filename=\"compare.svg\"; filename*=UTF-8''{quote(fn)}"
                    self._send_bytes(svg.encode("utf-8"), "image/svg+xml; charset=utf-8", extra_headers=hdr)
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
                if path == "/api/font/upload":
                    fname = unquote(self.headers.get("X-Filename", "font.ttf"))
                    data = self._read_body()
                    if not data:
                        raise ValueError("上传的字体文件为空。")
                    state = project.load_font_bytes(data, fname)
                    self._send_json({"ok": True, **state})
                elif path == "/api/font/open-path":
                    body = self._read_json()
                    fpath = body.get("path", "")
                    if not fpath:
                        raise ValueError("缺少字体路径参数。")
                    state = project.load_font_file(fpath)
                    self._send_json({"ok": True, **state})
                elif path == "/api/ruler/open-path":
                    body = self._read_json()
                    info = project.load_custom_ruler(body.get("path", ""))
                    self._send_json({"ok": True, "ruler": info})
                elif path == "/api/ruler/reset":
                    info = project.reset_default_ruler()
                    self._send_json({"ok": True, "ruler": info})
                elif path == "/api/recipe/update":
                    body = self._read_json()
                    patch = body.get("patch", body)
                    replace = bool(body.get("replace", False))
                    recipe = project.update_recipe(patch, replace=replace)
                    self._send_json({"ok": True, "recipe": recipe, "revision": project._revision})
                elif path == "/api/recipe/profile":
                    body = self._read_json()
                    prof = body.get("profile", "standard")
                    keep = bool(body.get("keep_user_work", True))
                    recipe = project.switch_profile(prof, keep_user_work=keep)
                    self._send_json({"ok": True, "recipe": recipe, "revision": project._revision})
                elif path == "/api/recipe/import":
                    body = self._read_json()
                    raw_recipe = body.get("recipe", body)
                    res = project.load_recipe_json(raw_recipe)
                    self._send_json({"ok": True, **res})
                elif path == "/api/quick-fix":
                    body = self._read_json()
                    action = body.get("action", "all")
                    report = project.quick_fix(action)
                    self._send_json({"ok": True, "recipe": project.recipe, "audit": report})
                elif path == "/api/preview":
                    body = self._read_json()
                    text = str(body.get("text", ""))
                    direction = "ltr" if body.get("direction") == "ltr" else "ttb"
                    features = body.get("features") or {}
                    res = project.get_preview(text=text, direction=direction, features=features)
                    self._send_json({"ok": True, **res})
                elif path == "/api/stitch/candidates":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    if len(ch) != 1:
                        raise ValueError("请输入单个目标汉字。")
                    ids_ov = body.get("ids_override")
                    res = project.stitch_candidates(ch, ids_override=ids_ov)
                    self._send_json({"ok": True, **res})
                elif path == "/api/stitch/preview":
                    body = self._read_json()
                    spec = body.get("spec", {})
                    do_union = bool(body.get("do_union", False))
                    res = project.stitch_preview(spec, do_union=do_union)
                    self._send_json({"ok": True, **res})
                elif path == "/api/stitch/contours":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    op = "⿱" if body.get("op") == "⿱" else "⿰"
                    res = project.stitch_donor_contours(ch, op=op)
                    self._send_json({"ok": True, **res})
                elif path == "/api/stitch/save":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    spec = body.get("spec", {})
                    res = project.stitch_save(ch, spec)
                    self._send_json({"ok": True, **res, "stitches": project.recipe.get("stitches", {})})
                elif path == "/api/stitch/delete":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    res = project.stitch_delete(ch)
                    self._send_json({"ok": True, **res, "stitches": project.recipe.get("stitches", {})})
                elif path == "/api/stitch/scan-text":
                    body = self._read_json()
                    text = str(body.get("text", ""))
                    res = project.stitch_scan_text(text)
                    self._send_json({"ok": True, "missing": res})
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
