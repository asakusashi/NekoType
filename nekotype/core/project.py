"""
共用字体工程管理器（project）
- 持有原 TTF 字节流与当前配方（Recipe）
- 按需构建整修后的 TTF（内存 BytesIO 缓存，改配方自动失效重建）
- 支持一键修复单项 / 按当前规则全部修复
- 支持导出改名 + 递增版本号的 TTF（避开 Photoshop 字体缓存）与配方 JSON
- 支持配方重放与冲突检测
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
from nekotype.core.audit import detect_font_style, get_font_basic_info, run_audit
from nekotype.core.ligatures import apply_ligatures, build_ligatures_preview_data
from nekotype.core.ot_builder import apply_gpos_updates, apply_gsub_updates
from nekotype.core.punctuation import apply_punctuation, build_punctuation_grid_data
from nekotype.core.recipe import (
    apply_profile_defaults,
    detect_replay_conflicts,
    make_default_recipe,
    normalize_recipe,
)
from nekotype.core.ruler import load_default_ruler, measure_custom_ruler
from nekotype.core.shaper import build_comparison_sheet_svg, shape_text_svg_data
from nekotype.core.stitcher import (
    apply_stitches,
    compose_stitched_path,
    extract_missing_from_text,
    generate_candidates,
    inspect_donor_contours,
)
from nekotype.core.vmetrics import (
    apply_vertical_metrics,
    build_vertical_gpos_data,
    compute_vert_origin_y,
)


def _ascii_postscript_name(text: str, version_num: int) -> str:
    """构造符合 OpenType 规范的 PostScript 名（仅允许 ASCII 字母/数字/连字符，≤63 字节）。"""
    parts = re.findall(r"[A-Za-z0-9]+", text)
    base = "".join(parts)
    if not base:
        base = "NekoTypeFont"
    suffix = f"-NKv{version_num}"
    return (base[: 63 - len(suffix)] + suffix)


def rename_font_for_export(
    font: TTFont,
    base_family: str,
    suffix: str = "整修",
    version_num: int = 1,
    custom_family: str = "",
) -> dict[str, str]:
    """
    更新 name 表与 head.fontRevision，避开 Photoshop / macOS / Windows 字体缓存。
    例如：「Aa剪刀石头布」 -> 「Aa剪刀石头布（整修 v1）」
    """
    if custom_family.strip():
        new_family = custom_family.strip()
    else:
        clean_base = re.sub(r"[（(]\s*整修\s*v?\d+\s*[）)]$", "", base_family).strip()
        tag = suffix.strip() or "整修"
        new_family = f"{clean_base}（{tag} v{version_num}）"

    subfamily = "Regular"
    full_name = new_family
    tag_hash = int(hashlib.md5(new_family.encode("utf-8")).hexdigest()[:4], 16) % 997
    ps_name = _ascii_postscript_name(base_family + f"{tag_hash}", version_num)
    ver_str = f"Version {version_num}.000;NekoType {APP_VERSION}"
    unique_id = f"{ps_name};{version_num}.000;{APP_EN_NAME}"
    credit_note = f"Modified by {APP_EN_NAME} ({APP_CREDIT})"

    name_tbl = font["name"]
    # 移除可能导致 PS 认回旧字体的 ID 1, 2, 3, 4, 5, 6, 16, 17, 18, 21, 22
    replace_ids = {1, 2, 3, 4, 5, 6, 16, 17, 18}
    name_tbl.names = [r for r in name_tbl.names if r.nameID not in replace_ids]

    # 写入 Windows Unicode BMP（简体中文 0x0804 + 英文 0x0409）
    for lang_id in (0x0409, 0x0804):
        name_tbl.setName(new_family, 1, 3, 1, lang_id)
        name_tbl.setName(subfamily, 2, 3, 1, lang_id)
        name_tbl.setName(unique_id, 3, 3, 1, lang_id)
        name_tbl.setName(full_name, 4, 3, 1, lang_id)
        name_tbl.setName(ver_str, 5, 3, 1, lang_id)
        name_tbl.setName(ps_name, 6, 3, 1, lang_id)
        name_tbl.setName(new_family, 16, 3, 1, lang_id)
        name_tbl.setName(subfamily, 17, 3, 1, lang_id)

    # 写入 Mac Roman 英文兜底（ASCII 安全，避免老软件乱码）
    ascii_fam = f"{_ascii_postscript_name(base_family, version_num)}"
    name_tbl.setName(ascii_fam, 1, 1, 0, 0)
    name_tbl.setName(subfamily, 2, 1, 0, 0)
    name_tbl.setName(unique_id, 3, 1, 0, 0)
    name_tbl.setName(ascii_fam, 4, 1, 0, 0)
    name_tbl.setName(ver_str, 5, 1, 0, 0)
    name_tbl.setName(ps_name, 6, 1, 0, 0)

    # 在 Description (ID 10) 追加工具署名
    name_tbl.setName(credit_note, 10, 3, 1, 0x0409)
    name_tbl.setName(f"由野猫修字台（{APP_EN_NAME}）整修 · {APP_CREDIT}", 10, 3, 1, 0x0804)

    font["head"].fontRevision = float(version_num)
    return {
        "family": new_family,
        "ps_name": ps_name,
        "version": ver_str,
    }


def _recalc_vhea_metrics(font: TTFont) -> None:
    """重算 vhea 的 advanceHeightMax / minTopSideBearing / minBottomSideBearing / yMaxExtent。"""
    if "vhea" not in font or "vmtx" not in font:
        return
    vh = font["vhea"]
    vm = font["vmtx"].metrics
    glyf = font["glyf"]
    max_adv = 0
    min_tsb = None
    min_bsb = None
    max_ext = None
    for gn in font.getGlyphOrder():
        adv, tsb = vm.get(gn, (int(font["head"].unitsPerEm), 0))
        if adv > max_adv:
            max_adv = adv
        g = glyf.get(gn)
        if g is not None and g.numberOfContours != 0:
            if not hasattr(g, "yMax"):
                g.recalcBounds(glyf)
            gh = int(getattr(g, "yMax", 0) - getattr(g, "yMin", 0))
            bsb = adv - (tsb + gh)
            ext = tsb + gh
            min_tsb = tsb if min_tsb is None else min(min_tsb, tsb)
            min_bsb = bsb if min_bsb is None else min(min_bsb, bsb)
            max_ext = ext if max_ext is None else max(max_ext, ext)
    vh.advanceHeightMax = max(1, max_adv)
    vh.minTopSideBearing = int(min_tsb or 0)
    vh.minBottomSideBearing = int(min_bsb or 0)
    vh.yMaxExtent = int(max_ext or max_adv)
    vh.numberOfVMetrics = len(font.getGlyphOrder())


class FontProject:
    """当前打开的字体工程（线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.ruler: dict[str, Any] = load_default_ruler()
        self.orig_bytes: bytes | None = None
        self.orig_path: str = ""
        self.file_name: str = ""
        self._orig_font: TTFont | None = None
        self._orig_order: list[str] = []
        self.basic_info: dict[str, Any] | None = None
        self.style_info: dict[str, Any] | None = None
        self.recipe: dict[str, Any] = make_default_recipe("standard")
        self.conflicts: list[dict[str, Any]] = []

        # 修改后字体缓存
        self._dirty: bool = True
        self._mod_font: TTFont | None = None
        self._mod_bytes: bytes | None = None
        self._mod_order: list[str] = []
        self._build_stats: dict[str, Any] = {}
        self._vert_origin_y: float = 880.0
        self._vert_origin_info: dict[str, Any] = {}
        self._revision: int = 0

    @property
    def loaded(self) -> bool:
        return self.orig_bytes is not None and self._orig_font is not None

    def load_font_bytes(self, data: bytes, file_name: str, source_path: str = "") -> dict[str, Any]:
        with self._lock:
            font = TTFont(io.BytesIO(data))
            if "glyf" not in font:
                raise ValueError("当前版本仅支持 TrueType（.ttf）轮廓字体，暂不支持 CFF（.otf）。")
            self.orig_bytes = data
            self.file_name = file_name
            self.orig_path = source_path
            self._orig_font = font
            self._orig_order = list(font.getGlyphOrder())
            self.basic_info = get_font_basic_info(font, file_name=file_name)
            self.style_info = detect_font_style(font)
            rec_profile = self.style_info["recommended"]
            self.recipe = make_default_recipe(rec_profile, font_name=self.basic_info["family"])
            self.conflicts = []
            self._invalidate()
            return self.get_state_summary()

    def load_font_file(self, path: str | Path) -> dict[str, Any]:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"找不到字体文件：{p}")
        data = p.read_bytes()
        return self.load_font_bytes(data, p.name, source_path=str(p))

    def load_custom_ruler(self, path: str | Path) -> dict[str, Any]:
        with self._lock:
            p = Path(path).expanduser().resolve()
            self.ruler = measure_custom_ruler(p)
            self._invalidate()
            return {"name": self.ruler["name"], "source": self.ruler["source"]}

    def reset_default_ruler(self) -> dict[str, Any]:
        with self._lock:
            self.ruler = load_default_ruler()
            self._invalidate()
            return {"name": self.ruler["name"], "source": self.ruler["source"]}

    def _invalidate(self) -> None:
        self._dirty = True
        self._mod_font = None
        self._mod_bytes = None
        self._mod_order = []
        self._revision += 1

    def _require_loaded(self) -> None:
        if not self.loaded:
            raise RuntimeError("请先载入一个 TTF 字体文件。")

    def update_recipe(self, patch: dict[str, Any], replace: bool = False) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            if replace:
                self.recipe = normalize_recipe(patch)
            else:
                merged = copy.deepcopy(self.recipe)
                self._deep_patch(merged, patch)
                self.recipe = normalize_recipe(merged)
            self._invalidate()
            return self.recipe

    def switch_profile(self, profile: str, keep_user_work: bool = True) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            self.recipe = apply_profile_defaults(self.recipe, profile, keep_user_work=keep_user_work)
            self._invalidate()
            return self.recipe

    def load_recipe_json(self, raw: dict[str, Any]) -> dict[str, Any]:
        """载入外部配方 JSON 并检测重放冲突。"""
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            norm = normalize_recipe(raw)
            self.conflicts = detect_replay_conflicts(self._orig_font, norm)
            self.recipe = norm
            self._invalidate()
            return {
                "recipe": self.recipe,
                "conflicts": self.conflicts,
            }

    def quick_fix(self, action: str) -> dict[str, Any]:
        """响应体检页的单项「一键修复」或「按当前规则全部修复」。"""
        with self._lock:
            self._require_loaded()
            r = copy.deepcopy(self.recipe)
            if action == "all":
                r["vmetrics"]["enabled"] = True
                r["vmetrics"]["fix_tsb"] = True
                r["vmetrics"]["fix_vhea_sign"] = True
                r["vmetrics"]["fix_blank_advance"] = True
                r["vmetrics"]["punct_squeeze_enabled"] = True
                r["punctuation"]["enabled"] = True
                r["punctuation"]["fix_horizontal"] = True
                r["punctuation"]["fix_vertical"] = True
                r["punctuation"]["wire_existing_vert"] = True
                r["punctuation"]["generate_missing_vert"] = True
                r["ligatures"]["enabled"] = True
                r["ligatures"]["exclaim_enabled"] = True
                r["ligatures"]["long_wave"] = True
            elif action == "fix_vmetrics":
                r["vmetrics"]["enabled"] = True
                r["vmetrics"]["fix_tsb"] = True
                r["vmetrics"]["fix_vhea_sign"] = True
                r["vmetrics"]["fix_blank_advance"] = True
                r["vmetrics"]["punct_squeeze_enabled"] = True
            elif action == "fix_h_linegap":
                r["vmetrics"]["enabled"] = True
                r["vmetrics"]["fix_h_linegap"] = True
                r["vmetrics"]["target_h_linegap"] = 0
            elif action == "fix_punctuation":
                r["punctuation"]["enabled"] = True
                r["punctuation"]["fix_horizontal"] = True
                r["punctuation"]["fix_vertical"] = True
                r["punctuation"]["wire_existing_vert"] = True
                r["punctuation"]["generate_missing_vert"] = True
            elif action == "fix_ligatures":
                r["ligatures"]["enabled"] = True
                r["ligatures"]["exclaim_enabled"] = True
                r["ligatures"]["long_wave"] = True
            self.recipe = normalize_recipe(r)
            self._invalidate()
            self.ensure_built()
            return self.get_audit_report()

    @staticmethod
    def _deep_patch(dst: dict[str, Any], src: dict[str, Any]) -> None:
        for k, v in src.items():
            if k in ("h_overrides", "v_overrides", "h_rotations", "v_rotations", "stitches") and isinstance(v, dict):
                dst.setdefault(k, {})
                for sk, sv in v.items():
                    if sv is None:
                        dst[k].pop(sk, None)
                    else:
                        dst[k][sk] = copy.deepcopy(sv)
            elif k in dst and isinstance(dst[k], dict) and isinstance(v, dict):
                FontProject._deep_patch(dst[k], v)
            else:
                dst[k] = copy.deepcopy(v)

    def _build_font_instance(self, for_export: bool = False) -> tuple[TTFont, dict[str, Any]]:
        """从原始字节流干净地执行整套整修流水线。"""
        assert self.orig_bytes is not None
        t0 = time.perf_counter()
        font = TTFont(io.BytesIO(self.orig_bytes))
        vm_cfg = self.recipe["vmetrics"]
        p_cfg = self.recipe["punctuation"]
        l_cfg = self.recipe["ligatures"]
        stitches = self.recipe.get("stitches", {})
        tol_1000 = int(self.recipe.get("tolerance", 20))
        profile = self.recipe.get("profile", "standard")

        # 0. 计算全局竖排原点 vertOriginY
        baseline_mode = vm_cfg.get("baseline_mode", "mean_ink" if profile == "handwriting" else "standard_em")
        vert_origin_y, vo_info = compute_vert_origin_y(font, baseline_mode=baseline_mode)

        # 1. 先写入拼字补字（这样后续模块 1 统一 tsb 与 GPOS vpal 会自动覆盖新字！）
        stitch_stats = apply_stitches(font, stitches, vert_origin_y=vert_origin_y)

        # 2. 模块 2：横排/竖排标点处理（先生成 vert 映射与新竖排字形）
        vert_map, punct_stats = apply_punctuation(
            font,
            self.ruler,
            p_cfg,
            tolerance_1000=tol_1000,
            vert_origin_y=vert_origin_y,
            profile=profile,
        )

        # 3. 模块 3：连字 dlig + 可选 ss01（长波浪/破折号/省略号的竖排变体同步写进 vert_map）
        ss01_map, dlig_map, dlig_post_vert, lig_stats = apply_ligatures(
            font,
            l_cfg,
            vert_map=vert_map,
            vert_origin_y=vert_origin_y,
        )

        # 4. 统一编译 GSUB（严格保证 ss01 -> dlig -> vert 顺序）
        need_gsub = p_cfg.get("enabled") or l_cfg.get("enabled")
        gsub_counts = {"ss01": 0, "dlig": 0, "vert": 0}
        if need_gsub:
            gsub_counts = apply_gsub_updates(
                font,
                ss01_map=ss01_map if l_cfg.get("enabled") else None,
                dlig_map=dlig_map if l_cfg.get("enabled") else None,
                vert_map=vert_map if (p_cfg.get("enabled") or l_cfg.get("enabled")) else None,
                dlig_post_vert_map=dlig_post_vert if l_cfg.get("enabled") else None,
            )

        # 5. 模块 1：竖排度量（含所有新生成的标点/连字/拼字字形的统一 tsb）
        vmetrics_stats = apply_vertical_metrics(font, vm_cfg, vert_origin_y=vert_origin_y)

        # 6. 编译 GPOS（vpal / vhal / vkrn）
        vpal_map, vhal_map, vkrn_pairs = build_vertical_gpos_data(
            font,
            vm_cfg,
            vert_map=vert_map,
            vert_origin_y=vert_origin_y,
        )
        gpos_counts = apply_gpos_updates(
            font,
            vpal_map=vpal_map,
            vhal_map=vhal_map,
            vkrn_pairs=vkrn_pairs,
        )

        _recalc_vhea_metrics(font)

        export_names = None
        if for_export:
            exp = self.recipe.get("export", {})
            base_fam = (self.basic_info or {}).get("family", "NekoTypeFont")
            export_names = rename_font_for_export(
                font,
                base_family=base_fam,
                suffix=exp.get("name_suffix", "整修"),
                version_num=int(exp.get("version_num", 1)),
                custom_family=exp.get("custom_family_name", ""),
            )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        stats = {
            "elapsed_ms": elapsed_ms,
            "vert_origin": vo_info,
            "stitches": stitch_stats,
            "punctuation": punct_stats,
            "ligatures": lig_stats,
            "vmetrics": vmetrics_stats,
            "gsub": gsub_counts,
            "gpos": gpos_counts,
            "export_names": export_names,
        }
        return font, stats

    def ensure_built(self) -> None:
        with self._lock:
            self._require_loaded()
            if not self._dirty and self._mod_font is not None and self._mod_bytes is not None:
                return
            mod_font, stats = self._build_font_instance(for_export=False)
            buf = io.BytesIO()
            mod_font.save(buf)
            self._mod_bytes = buf.getvalue()
            # 直接保留内存 TTFont 与 glyphOrder
            self._mod_font = mod_font
            self._mod_order = list(mod_font.getGlyphOrder())
            self._build_stats = stats
            self._vert_origin_y = float(stats["vert_origin"]["vert_origin_y"])
            self._vert_origin_info = stats["vert_origin"]
            self._dirty = False

    def get_state_summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "app": {
                    "name": APP_NAME,
                    "en_name": APP_EN_NAME,
                    "version": APP_VERSION,
                    "credit": APP_CREDIT,
                },
                "loaded": self.loaded,
                "file_name": self.file_name,
                "basic": self.basic_info,
                "style": self.style_info,
                "ruler": {"name": self.ruler["name"], "source": self.ruler.get("source", "")},
                "recipe": self.recipe,
                "conflicts": self.conflicts,
                "revision": self._revision,
            }

    def get_audit_report(self) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            self.ensure_built()
            assert self._mod_font is not None
            tol = int(self.recipe.get("tolerance", 20))
            profile = self.recipe.get("profile", "standard")
            before = run_audit(self._orig_font, self.ruler, tol, profile, self.file_name)
            after = run_audit(self._mod_font, self.ruler, tol, profile, self.file_name)
            return {
                "before": before,
                "after": after,
                "build_stats": self._build_stats,
                "recipe_profile": profile,
                "tolerance": tol,
            }

    def get_preview(
        self,
        text: str,
        direction: str = "ttb",
        features: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            self.ensure_built()
            assert self.orig_bytes is not None and self._mod_bytes is not None and self.basic_info is not None
            upem = int(self.basic_info["upem"])
            orig_data = shape_text_svg_data(
                self.orig_bytes,
                self._orig_order,
                upem,
                0.88 * upem,
                text,
                direction=direction,
                features=features,
            )
            mod_data = shape_text_svg_data(
                self._mod_bytes,
                self._mod_order,
                upem,
                self._vert_origin_y,
                text,
                direction=direction,
                features=features,
            )
            return {
                "direction": direction,
                "upem": upem,
                "vert_origin": self._vert_origin_info,
                "build_stats": self._build_stats,
                "orig": orig_data,
                "mod": mod_data,
            }

    def get_punctuation_grid(self, mode: str = "v") -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            self.ensure_built()
            assert self._orig_font is not None and self._mod_font is not None
            return build_punctuation_grid_data(
                self._orig_font,
                self._mod_font,
                self.ruler,
                self.recipe,
                self._vert_origin_y,
                mode=mode,
            )

    def get_ligatures_preview(self) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            self.ensure_built()
            assert self._mod_font is not None
            return build_ligatures_preview_data(self._mod_font, self.recipe, self._vert_origin_y)

    def stitch_candidates(self, char: str, ids_override: str | None = None) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            return generate_candidates(
                self._orig_font,
                char,
                ids_override=ids_override,
                profile=self.recipe.get("profile", "standard"),
            )

    def stitch_preview(self, spec: dict[str, Any], do_union: bool = False) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            _, info = compose_stitched_path(self._orig_font, spec, do_union=do_union)
            info["upem"] = int(self._orig_font["head"].unitsPerEm)
            info["em_top"] = round(self._vert_origin_y, 1)
            info["em_bottom"] = round(self._vert_origin_y - info["upem"], 1)
            return info

    def stitch_donor_contours(self, donor_char: str, op: str = "⿰") -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            return inspect_donor_contours(self._orig_font, donor_char, op=op)

    def stitch_save(self, target_char: str, spec: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            if len(target_char) != 1:
                raise ValueError("目标字符必须为单个汉字。")
            self.recipe.setdefault("stitches", {})[target_char] = copy.deepcopy(spec)
            self._invalidate()
            return {"char": target_char, "total_stitched": len(self.recipe["stitches"])}

    def stitch_delete(self, target_char: str) -> dict[str, Any]:
        with self._lock:
            self._require_loaded()
            self.recipe.get("stitches", {}).pop(target_char, None)
            self._invalidate()
            return {"char": target_char, "total_stitched": len(self.recipe.get("stitches", {}))}

    def stitch_scan_text(self, text: str) -> list[dict[str, Any]]:
        with self._lock:
            self._require_loaded()
            assert self._orig_font is not None
            stitched = set(self.recipe.get("stitches", {}).keys())
            return extract_missing_from_text(self._orig_font, text, already_stitched=stitched)

    def export_ttf_bytes(self) -> tuple[bytes, str, dict[str, Any]]:
        with self._lock:
            self._require_loaded()
            exp_font, stats = self._build_font_instance(for_export=True)
            buf = io.BytesIO()
            exp_font.save(buf)
            family = stats["export_names"]["family"]
            safe_file = re.sub(r'[\\/:*?"<>|]+', "_", family).strip() + ".ttf"
            return buf.getvalue(), safe_file, stats

    def export_recipe_bytes(self) -> tuple[bytes, str]:
        with self._lock:
            self._require_loaded()
            exp = self.recipe.get("export", {})
            base_fam = (self.basic_info or {}).get("family", "font")
            ver = int(exp.get("version_num", 1))
            safe = re.sub(r'[\\/:*?"<>|]+', "_", f"{base_fam}_整修v{ver}").strip() + ".nekotype.json"
            payload = copy.deepcopy(self.recipe)
            payload["credit"] = APP_CREDIT
            payload["app"] = f"{APP_EN_NAME} {APP_VERSION}"
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            return data, safe

    def export_comparison_svg(
        self,
        direction: str = "ttb",
        features: dict[str, bool] | None = None,
    ) -> str:
        with self._lock:
            self._require_loaded()
            self.ensure_built()
            assert self.orig_bytes is not None and self._mod_bytes is not None and self.basic_info is not None
            exp = self.recipe.get("export", {})
            ver = int(exp.get("version_num", 1))
            suffix = exp.get("name_suffix", "整修")
            title = f"{self.basic_info['family']}（{suffix} v{ver}）"
            prof = "手写字体（宽松）" if self.recipe.get("profile") == "handwriting" else "标准字体"
            prof += f" · 容差 {self.recipe.get('tolerance', 20)}u"
            default_feats = {
                "vert": direction == "ttb",
                "dlig": True,
                "ss01": bool(self.recipe.get("ligatures", {}).get("ss01_slanted_exclaim", False)),
                "vpal": bool(self.recipe.get("vmetrics", {}).get("vpal_enabled", False)),
                "vkrn": bool(self.recipe.get("vmetrics", {}).get("punct_squeeze_enabled", True)),
            }
            if features:
                default_feats.update(features)
            return build_comparison_sheet_svg(
                orig_bytes=self.orig_bytes,
                orig_order=self._orig_order,
                mod_bytes=self._mod_bytes,
                mod_order=self._mod_order,
                upem=int(self.basic_info["upem"]),
                vert_origin_y=self._vert_origin_y,
                font_title=title,
                profile_label=prof,
                direction=direction,
                stitched_chars=list(self.recipe.get("stitches", {}).keys()),
                features=default_feats,
            )
