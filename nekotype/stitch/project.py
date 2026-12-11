"""
拼字台工程管理器（project）
- 持有原 TTF 字节流（只读）与当前拼字记录（stitches）
- 仅在内存中构建新增字形（绝不修改原字体任何已有表与字形）
- 导出前强制运行 verify_untouched 自检，通过才允许导出
- 支持可选的发版改名开关（严格遵循 OpenType/macOS/Windows/PS 规则）
- 支持撤销/重做栈与批量确认
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

from nekotype import APP_CREDIT, APP_EN_NAME, APP_NAME, APP_VERSION
from nekotype.shared.glyph_ops import (
    glyph_to_svg_d as _glyph_svg_d,
    is_cff_font,
)
from nekotype.shared.naming import get_font_basic_info, rename_font_for_export
from nekotype.stitch.demo_font import get_demo_font_bytes
from nekotype.stitch.recipe import (
    detect_replay_conflicts,
    make_default_recipe,
    normalize_recipe,
    normalize_stitch_spec,
)
from nekotype.stitch.stitcher import (
    apply_stitches,
    compose_stitched_path,
    extract_missing_from_text,
    generate_candidates,
    inspect_donor_contours,
)
from nekotype.stitch.verify import verify_untouched

REFERENCE_CONTRAST_CHARS = "永国的明好是我在有"


class StitchProject:
    """当前打开的字体拼字工程（线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.orig_bytes: bytes | None = None
        self.orig_path: str = ""
        self.file_name: str = ""
        self.is_demo: bool = False
        self._orig_font: TTFont | None = None
        self._orig_order: list[str] = []
        self.basic_info: dict[str, Any] | None = None
        self.recipe: dict[str, Any] = make_default_recipe()
        self.conflicts: list[dict[str, Any]] = []
        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []
        self._dirty_since_export: bool = False
        self.last_exported_path: str = ""
        self._export_cache: tuple[tuple[Any, ...], bytes, str, dict[str, Any]] | None = None
        self._revision: int = 0

    @property
    def loaded(self) -> bool:
        return self.orig_bytes is not None and self._orig_font is not None

    @property
    def font_format(self) -> str:
        if self.basic_info and self.basic_info.get("font_format") == "otf":
            return "otf"
        return "ttf"

    def load_font_bytes(
        self,
        data: bytes,
        file_name: str,
        source_path: str = "",
        is_demo: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                font = TTFont(io.BytesIO(data), recalcTimestamp=False, recalcBBoxes=False)
            except Exception as exc:
                raise ValueError(
                    f"无法识别该字体文件（{exc}）。请确认它是未损坏的 .ttf 或 .otf 字体。"
                ) from exc
            if "CFF2" in font:
                raise ValueError(
                    "检测到 CFF2 可变字体（Variable OTF），暂不支持直接增量写入；请先使用静态实例的 .ttf 或 .otf 字体。"
                )
            if "glyf" not in font and "CFF " not in font:
                raise ValueError(
                    "未检测到 TrueType（glyf）或 OpenType（CFF）轮廓表，无法进行拼字。"
                )
            self.orig_bytes = data
            self.file_name = file_name
            self.orig_path = source_path
            self.is_demo = is_demo
            self._orig_font = font
            self._orig_order = list(font.getGlyphOrder())
            self.basic_info = get_font_basic_info(font, file_name=file_name, font_bytes=data)
            self.recipe = make_default_recipe(
                font_name=self.basic_info["family"],
                font_hash=self.basic_info["font_hash"],
            )
            self.conflicts = []
            self._undo_stack = []
            self._redo_stack = []
            self._dirty_since_export = False
            self.last_exported_path = ""
            self._export_cache = None
            self._revision += 1
            return self.get_state_summary()

    def load_font_file(self, path: str | Path) -> dict[str, Any]:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"找不到字体文件：{p}。请检查文件是否已被移动或删除。")
        data = p.read_bytes()
        return self.load_font_bytes(data, p.name, source_path=str(p), is_demo=False)

    def load_demo_font(self) -> dict[str, Any]:
        data = get_demo_font_bytes()
        return self.load_font_bytes(data, "NekoType-Demo.ttf", source_path="", is_demo=True)

    def _require_loaded(self) -> None:
        if not self.loaded:
            raise RuntimeError("请先拖入或打开一个 .ttf 或 .otf 字体文件（也可点击「试一试示例字体」）。")

    def _push_undo(self) -> None:
        self._undo_stack.append(copy.deepcopy(self.recipe["stitches"]))
        if len(self._undo_stack) > 80:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def has_unsaved_changes(self) -> bool:
        with self._lock:
            return bool(
                self.loaded
                and self._dirty_since_export
                and len(self.recipe.get("stitches", {})) > 0
            )

    def mark_exported(self, saved_path: str = "") -> None:
        with self._lock:
            self._dirty_since_export = False
            if saved_path:
                self.last_exported_path = saved_path

    def get_state_summary(self) -> dict[str, Any]:
        with self._lock:
            stitch_count = len(self.recipe.get("stitches", {}))
            return {
                "app": {
                    "name": APP_NAME,
                    "en_name": APP_EN_NAME,
                    "version": APP_VERSION,
                    "credit": APP_CREDIT,
                },
                "loaded": self.loaded,
                "is_demo": self.is_demo,
                "file_name": self.file_name,
                "orig_path": self.orig_path,
                "basic": self.basic_info,
                "recipe": self.recipe,
                "conflicts": self.conflicts,
                "can_undo": len(self._undo_stack) > 0,
                "can_redo": len(self._redo_stack) > 0,
                "dirty": self._dirty_since_export,
                "unsaved_count": stitch_count if self._dirty_since_export else 0,
                "last_exported_path": self.last_exported_path,
                "revision": self._revision,
            }

    def scan_text(self, text: str) -> list[dict[str, Any]]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            stitched = set(self.recipe.get("stitches", {}).keys())
            return extract_missing_from_text(self._orig_font, text, already_stitched=stitched)

    def stitch_candidates(self, char: str, ids_override: str | None = None) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            return generate_candidates(self._orig_font, char, ids_override=ids_override)

    def stitch_donor_contours(self, donor_char: str, op: str = "⿰") -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            return inspect_donor_contours(self._orig_font, donor_char, op=op)

    def stitch_preview(
        self,
        spec: dict[str, Any],
        target_char: str = "",
        sample_text: str = "",
        ref_char: str = "",
    ) -> dict[str, Any]:
        """预览不做布尔并集；同时返回参考字叠影、同字体常用字对比与台词横/竖排预览。"""
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            font = self._orig_font
            upem = int(font["head"].unitsPerEm)
            em_top = round(0.88 * upem, 1)
            em_bottom = round(em_top - upem, 1)
            cmap = font.getBestCmap() or {}

            norm_spec = normalize_stitch_spec(spec or {})
            if norm_spec["donor_a"] or norm_spec["donor_b"]:
                _, info = compose_stitched_path(font, norm_spec, do_union=False)
            else:
                info = {"ok": True, "svg_a": "", "svg_b": "", "svg_merged": ""}
            info["upem"] = upem
            info["em_top"] = em_top
            info["em_bottom"] = em_bottom

            # 目标字在原字体中若已存在，附带其原轮廓供前端预览原字
            if len(target_char) == 1 and ord(target_char) in cmap:
                info["existing_svg"] = _glyph_svg_d(font, cmap[ord(target_char)])
            else:
                info["existing_svg"] = ""

            # 参考叠影字（可来自原字体任意已有字，例如 鐗）
            rc = (ref_char or "").strip()
            if len(rc) == 1:
                if ord(rc) in cmap:
                    info["ref_glyph"] = {
                        "char": rc,
                        "exists": True,
                        "svg_d": _glyph_svg_d(font, cmap[ord(rc)]),
                    }
                else:
                    info["ref_glyph"] = {"char": rc, "exists": False, "svg_d": ""}
            else:
                info["ref_glyph"] = None

            # 同字体常用对照字
            ref_glyphs: list[dict[str, Any]] = []
            for ch in REFERENCE_CONTRAST_CHARS:
                if ch == target_char or ord(ch) not in cmap:
                    continue
                gn = cmap[ord(ch)]
                d = _glyph_svg_d(font, gn)
                if d:
                    ref_glyphs.append({"char": ch, "svg_d": d})
                if len(ref_glyphs) >= 3:
                    break
            info["contrast_chars"] = ref_glyphs

            # 放进台词里看（横排/竖排共用渲染字符序列）
            line = (sample_text or "").strip()
            if not line:
                avail = [c for c in "他说的字很明白" if ord(c) in cmap]
                prefix = "".join(avail[:2]) or "测试"
                suffix = "".join(avail[2:4]) or "！"
                line = f"{prefix}{target_char or '？'}{suffix}"
            elif target_char and target_char not in line:
                line = line[:3] + target_char + line[3:6]

            line_glyphs: list[dict[str, Any]] = []
            hmtx = font["hmtx"].metrics
            for ch in line[:12]:
                if ch == target_char and info.get("ok") and (info.get("svg_a") or info.get("svg_b")):
                    line_glyphs.append({
                        "char": ch,
                        "is_target": True,
                        "svg_a": info["svg_a"],
                        "svg_b": info["svg_b"],
                        "svg_d": "",
                        "aw": upem,
                    })
                elif ord(ch) in cmap:
                    gn = cmap[ord(ch)]
                    aw = int(hmtx.get(gn, (upem, 0))[0])
                    line_glyphs.append({
                        "char": ch,
                        "is_target": False,
                        "svg_d": _glyph_svg_d(font, gn),
                        "aw": aw,
                    })
                else:
                    line_glyphs.append({
                        "char": ch,
                        "is_target": False,
                        "svg_d": "",
                        "missing": True,
                        "aw": upem,
                    })
            info["sentence_glyphs"] = line_glyphs
            return info

    def confirm_stitch(self, target_char: str, spec: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            if len(target_char) != 1:
                raise ValueError("目标字符必须为单个汉字。")
            self._push_undo()
            self.recipe.setdefault("stitches", {})[target_char] = normalize_stitch_spec(spec)
            self._dirty_since_export = True
            self._export_cache = None
            self._revision += 1
            return self.get_state_summary()

    def confirm_batch(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """批量模式：为多个缺字一键应用候选（如第一名候选）。"""
        with self._lock:
            self._require_loaded()
            if not items:
                return self.get_state_summary()
            self._push_undo()
            stitches = self.recipe.setdefault("stitches", {})
            added = 0
            for item in items:
                ch = str(item.get("char", "")).strip()
                spec = item.get("spec")
                if len(ch) == 1 and isinstance(spec, dict):
                    stitches[ch] = normalize_stitch_spec(spec)
                    added += 1
            if added:
                self._dirty_since_export = True
                self._export_cache = None
                self._revision += 1
            else:
                self._undo_stack.pop()
            return {**self.get_state_summary(), "batch_added": added}

    def delete_stitch(self, target_char: str) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            if target_char in self.recipe.get("stitches", {}):
                self._push_undo()
                self.recipe["stitches"].pop(target_char, None)
                self._dirty_since_export = bool(self.recipe["stitches"])
                self._export_cache = None
                self._revision += 1
            return self.get_state_summary()

    def undo(self) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            if not self._undo_stack:
                return self.get_state_summary()
            self._redo_stack.append(copy.deepcopy(self.recipe.get("stitches", {})))
            self.recipe["stitches"] = self._undo_stack.pop()
            self._dirty_since_export = bool(self.recipe["stitches"])
            self._export_cache = None
            self._revision += 1
            return self.get_state_summary()

    def redo(self) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            if not self._redo_stack:
                return self.get_state_summary()
            self._undo_stack.append(copy.deepcopy(self.recipe.get("stitches", {})))
            self.recipe["stitches"] = self._redo_stack.pop()
            self._dirty_since_export = bool(self.recipe["stitches"])
            self._export_cache = None
            self._revision += 1
            return self.get_state_summary()

    def update_export_options(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            exp = self.recipe.setdefault("export", {})
            if "rename_enabled" in patch:
                exp["rename_enabled"] = bool(patch["rename_enabled"])
            if patch.get("bump_mode") in ("minor", "major"):
                exp["bump_mode"] = patch["bump_mode"]
            if isinstance(patch.get("custom_family_name"), str):
                exp["custom_family_name"] = patch["custom_family_name"].strip()
            if "include_credit" in patch:
                exp["include_credit"] = bool(patch["include_credit"])
            if "include_recipe_file" in patch:
                exp["include_recipe_file"] = bool(patch["include_recipe_file"])
            self._revision += 1
            return self.recipe["export"]

    def import_recipe_json(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None and self.basic_info is not None
            self._push_undo()
            norm = normalize_recipe(
                raw,
                font_name=self.basic_info["family"],
                font_hash=self.basic_info["font_hash"],
            )
            self.conflicts = detect_replay_conflicts(self._orig_font, norm)
            self.recipe = norm
            self._dirty_since_export = bool(norm.get("stitches"))
            self._export_cache = None
            self._revision += 1
            return {
                **self.get_state_summary(),
                "conflicts": self.conflicts,
            }

    def _build_export_bytes(
        self,
        rename_enabled: bool | None = None,
        bump_mode: str | None = None,
        custom_family: str | None = None,
        include_credit: bool | None = None,
    ) -> tuple[bytes, str, dict[str, Any]]:
        """
        最小侵入构建管线：
        打开原字体（不重算时间戳/包围盒）→ 写入新增拼字 → 可选改名 → 保存 → verify_untouched 自检。
        """
        assert self.orig_bytes is not None and self.basic_info is not None
        exp_cfg = self.recipe.get("export", {})
        do_rename = bool(exp_cfg.get("rename_enabled", False) if rename_enabled is None else rename_enabled)
        b_mode = bump_mode if bump_mode in ("minor", "major") else exp_cfg.get("bump_mode", "minor")
        c_fam = exp_cfg.get("custom_family_name", "") if custom_family is None else custom_family
        credit_flag = bool(exp_cfg.get("include_credit", False) if include_credit is None else include_credit)

        cache_key = (self._revision, do_rename, b_mode, c_fam, credit_flag)
        if self._export_cache is not None and self._export_cache[0] == cache_key:
            _, cached_bytes, cached_file, cached_stats = self._export_cache
            return cached_bytes, cached_file, copy.deepcopy(cached_stats)

        t0 = time.perf_counter()

        font = TTFont(io.BytesIO(self.orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
        stitch_stats = apply_stitches(font, self.recipe.get("stitches", {}))

        export_names: dict[str, Any] | None = None
        if do_rename:
            export_names = rename_font_for_export(
                font,
                base_family=self.basic_info["family"],
                bump_mode=b_mode,
                custom_family=c_fam,
                include_credit=credit_flag,
            )

        buf = io.BytesIO()
        font.save(buf)
        out_bytes = buf.getvalue()

        verify_res = verify_untouched(
            self.orig_bytes,
            out_bytes,
            added_glyphs=stitch_stats["added_glyphs"],
            rename_enabled=do_rename,
            replaced_codepoints=stitch_stats["replaced_codepoints"],
        )
        if not verify_res["ok"]:
            raise RuntimeError("导出自检未通过，已拒绝导出：" + "；".join(verify_res["errors"]))

        ext = self.font_format
        if export_names:
            base_out = export_names["family"]
        else:
            stem = Path(self.file_name or f"font.{ext}").stem
            base_out = f"{stem}_拼字"
        safe_file = re.sub(r'[\\/:*?"<>|]+', "_", base_out).strip() + f".{ext}"

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        stats = {
            "elapsed_ms": elapsed_ms,
            "applied": stitch_stats["applied"],
            "skipped": stitch_stats["skipped"],
            "added_glyphs": stitch_stats["added_glyphs"],
            "rename_enabled": do_rename,
            "export_names": export_names,
            "orig_revision": self.basic_info["font_revision"],
            "new_revision": export_names["font_revision"] if export_names else self.basic_info["font_revision"],
            "file_name": safe_file,
            "bytes": len(out_bytes),
            "sha256": hashlib.sha256(out_bytes).hexdigest(),
            "verify": verify_res,
        }
        self._export_cache = (cache_key, out_bytes, safe_file, copy.deepcopy(stats))
        return out_bytes, safe_file, stats

    def get_export_preview(
        self,
        rename_enabled: bool | None = None,
        bump_mode: str | None = None,
        custom_family: str | None = None,
        include_credit: bool | None = None,
    ) -> dict[str, Any]:
        """导出前确认清单（含真实自检结果，不落盘，不清除未保存标记）。"""
        with self._lock:
            self._require_loaded()
            _bytes, safe_file, stats = self._build_export_bytes(
                rename_enabled=rename_enabled,
                bump_mode=bump_mode,
                custom_family=custom_family,
                include_credit=include_credit,
            )
            return {
                "file_name": safe_file,
                **stats,
            }

    def export_ttf_bytes(
        self,
        rename_enabled: bool | None = None,
        bump_mode: str | None = None,
        custom_family: str | None = None,
        include_credit: bool | None = None,
    ) -> tuple[bytes, str, dict[str, Any]]:
        """生成并自检导出字节流；未保存标记须在真实写盘或发送完毕后由调用方调用 mark_exported 清除。"""
        with self._lock:
            self._require_loaded()
            return self._build_export_bytes(
                rename_enabled=rename_enabled,
                bump_mode=bump_mode,
                custom_family=custom_family,
                include_credit=include_credit,
            )

    def export_recipe_bytes(self) -> tuple[bytes, str]:
        with self._lock:
            self._require_loaded()
            assert self.basic_info is not None
            base_fam = self.basic_info["family"] or "font"
            safe = re.sub(r'[\\/:*?"<>|]+', "_", f"{base_fam}_拼字记录").strip() + ".nekotype.json"
            payload = copy.deepcopy(self.recipe)
            payload["credit"] = APP_CREDIT
            payload["app"] = f"{APP_EN_NAME} {APP_VERSION}"
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            return data, safe


FontProject = StitchProject
