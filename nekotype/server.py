"""
零框架本地 HTTP API 与静态资源服务（server）
仅绑定 127.0.0.1，基于 Python 标准库 ThreadingHTTPServer，零第三方 Web 框架依赖。
将接口精简为 9 个核心拼字台端点：
  1. GET  /api/state              工程状态与本机 TTF 字体列表
  2. POST /api/font/open          打开字体（上传二进制 / 本机路径 / 示例字体）
  3. POST /api/stitch/scan        粘贴台词扫描缺字
  4. POST /api/stitch/candidates  生成 4×4 拼字候选
  5. POST /api/stitch/preview     拼字大图 + 同字体对比字 + 台词预览
  6. POST /api/stitch/contours    查看来源字独立轮廓（粘连手工分组）
  7. POST /api/stitch/confirm     确认单字或批量确认拼字
  8. POST /api/stitch/undo        撤销 / 重做 / 删除单字 / 导入拼字记录
  9. GET|POST /api/export         导出前自检清单 / 导出 TTF 与拼字记录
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

MAX_UPLOAD_BYTES = 120 * 1024 * 1024


def list_system_ttf_fonts(query: str = "", limit: int = 80) -> list[dict[str, str]]:
    """列出用户/系统字体目录里的 .ttf 文件，方便一键载入（绝不上传网络）。"""
    sys_name = platform.system()
    dirs: list[Path] = []
    if sys_name == "Darwin":
        dirs = [Path.home() / "Library" / "Fonts", Path("/Library/Fonts")]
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
            if not p.is_file() or p.suffix.lower() != ".ttf":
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

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            try:
                if not path.startswith("/api/"):
                    self._serve_static(path)
                    return

                if path == "/api/state":
                    include_fonts = qs.get("fonts", ["0"])[0] == "1"
                    q = qs.get("q", [""])[0]
                    payload: dict[str, Any] = {"ok": True, **project.get_state_summary()}
                    if include_fonts or q:
                        payload["system_fonts"] = list_system_ttf_fonts(query=q)
                    self._send_json(payload)
                elif path == "/api/export":
                    kind = qs.get("kind", ["ttf"])[0]
                    if kind == "recipe":
                        data, fname = project.export_recipe_bytes()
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
                        data, fname, _stats = project.export_ttf_bytes(
                            rename_enabled=rename_val,
                            bump_mode=bump_mode,
                            custom_family=custom_fam,
                        )
                        hdr = {
                            "Content-Disposition": (
                                f"attachment; filename=\"export.ttf\"; filename*=UTF-8''{quote(fname)}"
                            )
                        }
                        self._send_bytes(data, "font/ttf", extra_headers=hdr)
                        project.mark_exported(fname)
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
                if path == "/api/font/open":
                    ctype = (self.headers.get("Content-Type") or "").lower()
                    if "application/json" in ctype:
                        body = self._read_json()
                        if body.get("demo"):
                            state = project.load_demo_font()
                        elif body.get("path"):
                            state = project.load_font_file(str(body["path"]))
                        else:
                            raise ValueError("请提供本地字体路径或选择示例字体。")
                    else:
                        fname = unquote(self.headers.get("X-Filename", "font.ttf"))
                        if fname.lower().endswith(".otf"):
                            raise ValueError(
                                "检测到 .otf（CFF 轮廓）字体。NekoType 仅支持 .ttf（TrueType 轮廓），请先转成 .ttf 后再拖入。"
                            )
                        data = self._read_body()
                        if not data:
                            raise ValueError("拖入的字体文件为空，请重新选择。")
                        state = project.load_font_bytes(data, fname)
                    self._send_json({"ok": True, **state})

                elif path == "/api/stitch/scan":
                    body = self._read_json()
                    text = str(body.get("text", ""))
                    res = project.scan_text(text)
                    self._send_json({"ok": True, "missing": res})

                elif path == "/api/stitch/candidates":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    if len(ch) != 1:
                        raise ValueError("请输入单个需要补齐的汉字。")
                    ids_ov = body.get("ids_override")
                    res = project.stitch_candidates(ch, ids_override=ids_ov)
                    self._send_json({"ok": True, **res})

                elif path == "/api/stitch/preview":
                    body = self._read_json()
                    spec = body.get("spec", {})
                    target_char = str(body.get("char", "")).strip()
                    sample_text = str(body.get("sample_text", ""))
                    ref_char = str(body.get("ref_char", "")).strip()
                    res = project.stitch_preview(
                        spec,
                        target_char=target_char,
                        sample_text=sample_text,
                        ref_char=ref_char,
                    )
                    self._send_json({"ok": True, **res})

                elif path == "/api/stitch/contours":
                    body = self._read_json()
                    ch = str(body.get("char", "")).strip()
                    op = "⿱" if body.get("op") == "⿱" else "⿰"
                    res = project.stitch_donor_contours(ch, op=op)
                    self._send_json({"ok": True, **res})

                elif path == "/api/stitch/confirm":
                    body = self._read_json()
                    if isinstance(body.get("items"), list):
                        state = project.confirm_batch(body["items"])
                    else:
                        ch = str(body.get("char", "")).strip()
                        spec = body.get("spec", {})
                        state = project.confirm_stitch(ch, spec)
                    self._send_json({"ok": True, **state})

                elif path == "/api/stitch/undo":
                    body = self._read_json()
                    action = str(body.get("action", "undo"))
                    if action == "undo":
                        state = project.undo()
                    elif action == "redo":
                        state = project.redo()
                    elif action == "delete":
                        ch = str(body.get("char", "")).strip()
                        state = project.delete_stitch(ch)
                    elif action == "import":
                        raw = body.get("recipe", body)
                        state = project.import_recipe_json(raw)
                    else:
                        raise ValueError(f"未知撤销操作：{action}")
                    self._send_json({"ok": True, **state})

                elif path == "/api/export":
                    body = self._read_json()
                    action = str(body.get("action", "preview"))
                    if action == "options":
                        exp = project.update_export_options(body.get("export", body))
                        self._send_json({"ok": True, "export": exp})
                    else:
                        if isinstance(body.get("export"), dict):
                            project.update_export_options(body["export"])
                        preview = project.get_export_preview(
                            rename_enabled=body.get("rename_enabled"),
                            bump_mode=body.get("bump_mode"),
                            custom_family=body.get("custom_family_name"),
                            include_credit=body.get("include_credit"),
                        )
                        self._send_json({"ok": True, **preview})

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
