"""
修字台独立状态容器与构建管线（RepairProject）
已完成全面优化与修正：
- P2 + P3：快速档（即时返回构建与预览）+ 后台带版本号 CAS 完整核验线程（导出时强制同步完成）
- P4 + P6 + P7 + P8：只读 orig_font 缓存、sha256 体检结果缓存、预览字体/OT 映射按版本号缓存、yMax 头信息缓存
- O5 + O6：按 RepairItem.stage 自动分阶段；支持 restore_undeclared_tables 开关供测试检测越界
- U3 + U4 + U6 + U10 + U11：关联关闭返回提示、50 步撤销/重做栈、高亮+只看一项预览、风格参数改动反馈、推荐清单先确认后应用
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont
from fontTools.ttLib.tables.DefaultTable import DefaultTable

from nekotype import APP_EN_NAME, APP_VERSION
from nekotype.shared.glyph_ops import get_glyph_bounds
from nekotype.repair.base import RepairContext, RepairItem
from nekotype.repair.items import (
    ALL_EXCLAIM_COMBOS,
    ALL_REPAIR_ITEMS,
    REPAIR_GROUPS_ORDER,
    REPAIR_ITEM_MAP,
)
from nekotype.repair.ot_merge import (
    apply_gpos_incremental,
    apply_gsub_incremental,
    read_ligature_map,
    read_single_subst_map,
)
from nekotype.repair.report import build_fast_repair_report, build_repair_report
from nekotype.repair.ruler import SLOT_LABELS, SMALL_KANA, load_default_ruler
from nekotype.repair.style_detect import compute_vert_origin_y, detect_font_style
from nekotype.repair.verify import verify_repair_footprint
from nekotype.shared.glyph_ops import glyph_to_svg_d
from nekotype.shared.naming import get_font_basic_info
from nekotype.stitch.demo_font import get_demo_font_bytes

DEFAULT_PREVIEW_PRESETS: list[dict[str, str]] = [
    {"id": "punct", "label": "基础标点", "text": "「你好，世界。」他说：真的吗？"},
    {"id": "squeeze", "label": "连续标点紧排", "text": "「为什么？！」『停下……』「好！」"},
    {"id": "ligature", "label": "连字与长线", "text": "等等！！！！！什么！？！？波浪〜〜——……"},
    {"id": "kana", "label": "小假名与引号", "text": "「ちょっと待って！」“真的吗？”"},
]

SAFE_RECOMMENDED_IDS: tuple[str, ...] = (
    "vm.create",
    "vm.vhea_sign",
    "vm.blank_adv",
    "vm.vadv",
    "vm.tsb",
    "pu.v_wire",
    "pu.v_gen",
    "pu.quote",
    "pu.kana",
    "gp.vhal",
    "gp.vkrn",
    "lg.exclaim",
    "lg.wave",
)

# 按字体 sha256 缓存体检与风格识别结果（P7，同一字体反复打开秒进）
_FONT_AUDIT_CACHE: OrderedDict[str, tuple[dict[str, Any], dict[str, dict[str, Any]]]] = OrderedDict()
_AUDIT_CACHE_LIMIT = 16


def _read_gpos_single_adjustments(font: TTFont, feature_tag: str) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    if "GPOS" not in font:
        return out
    gpos = font["GPOS"].table
    if not gpos.FeatureList or not gpos.LookupList:
        return out
    indices: list[int] = []
    for fr in gpos.FeatureList.FeatureRecord:
        if fr.FeatureTag == feature_tag and fr.Feature:
            indices.extend(fr.Feature.LookupListIndex)
    for idx in sorted(set(indices)):
        if idx >= len(gpos.LookupList.Lookup):
            continue
        lk = gpos.LookupList.Lookup[idx]
        for st in lk.SubTable:
            if lk.LookupType == 9:
                st = st.ExtSubTable
            cov = getattr(getattr(st, "Coverage", None), "glyphs", []) or []
            if not cov:
                continue
            fmt = getattr(st, "Format", 0)
            if fmt == 1 and getattr(st, "Value", None) is not None:
                v = st.Value
                yp = int(getattr(v, "YPlacement", 0) or 0)
                ya = int(getattr(v, "YAdvance", 0) or 0)
                for gn in cov:
                    out[gn] = (yp, ya)
            elif fmt == 2 and getattr(st, "Value", None):
                for gn, v in zip(cov, st.Value):
                    yp = int(getattr(v, "YPlacement", 0) or 0)
                    ya = int(getattr(v, "YAdvance", 0) or 0)
                    out[gn] = (yp, ya)
    return out


def _read_gpos_vkrn_pairs(font: TTFont) -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    if "GPOS" not in font:
        return out
    gpos = font["GPOS"].table
    if not gpos.FeatureList or not gpos.LookupList:
        return out
    indices: list[int] = []
    for fr in gpos.FeatureList.FeatureRecord:
        if fr.FeatureTag == "vkrn" and fr.Feature:
            indices.extend(fr.Feature.LookupListIndex)
    for idx in sorted(set(indices)):
        if idx >= len(gpos.LookupList.Lookup):
            continue
        lk = gpos.LookupList.Lookup[idx]
        for st in lk.SubTable:
            if lk.LookupType == 9:
                st = st.ExtSubTable
            cov = getattr(getattr(st, "Coverage", None), "glyphs", []) or []
            if getattr(st, "Format", 0) == 1:
                for g1, pset in zip(cov, getattr(st, "PairSet", []) or []):
                    for pvr in getattr(pset, "PairValueRecord", []) or []:
                        v1 = getattr(pvr, "Value1", None)
                        if v1 and getattr(v1, "YAdvance", None):
                            out[(g1, pvr.SecondGlyph)] = int(v1.YAdvance)
    return out


class _PreviewFontBundle:
    """缓存预读取的 TTFont、cmap 与 GSUB/GPOS 查找表（P6）。"""

    def __init__(self, font: TTFont) -> None:
        self.font = font
        self.upem = float(font["head"].unitsPerEm)
        hhea = font["hhea"]
        self.vert_origin_y = (float(hhea.ascent) + float(hhea.descent)) / 2.0 + 0.5 * self.upem
        self.em_bottom = self.vert_origin_y - self.upem
        self.cmap: dict[int, str] = font.getBestCmap() or {}
        self.hmtx = font["hmtx"].metrics
        self.origins: dict[str, float] = {}
        self.vmtx = font["vmtx"].metrics if "vmtx" in font else {}
        self.vert_map = read_single_subst_map(font, "vert")
        self.salt_map = read_single_subst_map(font, "salt")
        self.ss01_map = read_single_subst_map(font, "ss01")
        self.liga_map = read_ligature_map(font, "liga")
        self.dlig_map = read_ligature_map(font, "dlig")
        self.vpal_adj = _read_gpos_single_adjustments(font, "vpal")
        self.vhal_adj = _read_gpos_single_adjustments(font, "vhal")
        self.vkrn_adj = _read_gpos_vkrn_pairs(font)


def _is_cjk_or_kana_char(ch: str) -> bool:
    if len(ch) != 1:
        return False
    cp = ord(ch)
    return (
        0x3040 <= cp <= 0x30FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
    )


def _char_highlighted_by_item(
    ch: str,
    feats: list[str],
    is_new: bool,
    highlight_item_id: str | None,
    ruler: dict[str, Any],
) -> bool:
    if not highlight_item_id:
        return False
    if highlight_item_id in ("pu.h_pos", "pu.grid", "pu.v_wire", "pu.v_gen"):
        puncts = ruler.get("punctuation", {})
        return any(c in puncts for c in ch)
    if highlight_item_id == "pu.quote":
        return any(c in "“”‘’" for c in ch)
    if highlight_item_id == "pu.kana":
        return any(c in SMALL_KANA for c in ch)
    if highlight_item_id == "pu.colon":
        return any(c in "：；" for c in ch)
    if highlight_item_id in ("lg.exclaim", "lg.slant", "lg.slant_lig"):
        return any(c in "！？" for c in ch) or ("dlig" in feats or "liga" in feats or "salt/ss01" in feats)
    if highlight_item_id == "lg.wave":
        return any(c in "〜～" for c in ch)
    if highlight_item_id == "lg.dash":
        return any(c in "—―─" for c in ch)
    if highlight_item_id == "lg.ellipsis":
        return "…" in ch
    if highlight_item_id == "gp.vhal":
        return "vhal" in feats or any(c in "、。，．「」『』（）《》〈〉【】〔〕｛｝［］“”‘’" for c in ch)
    if highlight_item_id == "gp.vkrn":
        return "vkrn" in feats or any(c in "、。，．「」『』（）！？：；・" for c in ch)
    if highlight_item_id in ("gp.vpal", "vm.tsb", "vm.vadv"):
        return all(_is_cjk_or_kana_char(c) for c in ch) or (highlight_item_id == "vm.vadv" and bool(feats or ch))
    if highlight_item_id == "vm.blank_adv":
        return any(c in ("\u3000", " ") for c in ch)
    return is_new or bool(feats)


def _layout_preview_svg(
    bundle: _PreviewFontBundle,
    text: str,
    direction: str,
    features: dict[str, bool],
    orig_glyph_count: int,
    ruler: dict[str, Any],
    highlight_item_id: str | None = None,
) -> dict[str, Any]:
    """使用缓存后的 FontTools 映射表进行轻量确定性排版（不调用 uharfbuzz）。"""
    upem = bundle.upem
    vert_origin_y = bundle.vert_origin_y
    em_bottom = bundle.em_bottom
    cmap = bundle.cmap
    hmtx = bundle.hmtx
    vmtx = bundle.vmtx
    is_vert = direction == "vertical"
    font = bundle.font
    glyph_id_map = font.getReverseGlyphMap()

    en_feats: set[str] = set()
    if is_vert and features.get("vert", True):
        en_feats.add("vert")
    for tag in ("liga", "dlig", "salt", "ss01", "vpal", "vhal", "vkrn"):
        if features.get(tag, True):
            en_feats.add(tag)

    vert_map = bundle.vert_map if "vert" in en_feats else {}
    slant_map: dict[str, str] = {}
    if "ss01" in en_feats:
        slant_map.update(bundle.ss01_map)
    if "salt" in en_feats:
        slant_map.update(bundle.salt_map)

    lig_map: dict[tuple[str, ...], tuple[str, str]] = {}
    if "liga" in en_feats:
        for seq, target in bundle.liga_map.items():
            lig_map[seq] = (target, "liga")
    if "dlig" in en_feats:
        for seq, target in bundle.dlig_map.items():
            lig_map[seq] = (target, "dlig")

    tokens: list[dict[str, Any]] = [
        {"ch": ch, "gn": cmap.get(ord(ch), ".notdef"), "feats": []}
        for ch in text
    ]

    if "vert" in en_feats:
        for tok in tokens:
            rep = vert_map.get(tok["gn"])
            if rep and rep != tok["gn"]:
                tok["gn"] = rep
                tok["feats"].append("vert")

    if slant_map:
        for tok in tokens:
            rep = slant_map.get(tok["gn"])
            if rep and rep != tok["gn"]:
                tok["gn"] = rep
                tok["feats"].append("salt/ss01")

    if lig_map:
        max_len = max((len(k) for k in lig_map), default=2)
        new_tokens: list[dict[str, Any]] = []
        i = 0
        while i < len(tokens):
            matched = False
            for L in range(min(max_len, len(tokens) - i), 1, -1):
                seq = tuple(tokens[i + k]["gn"] for k in range(L))
                if seq in lig_map:
                    lig_gn, feat_tag = lig_map[seq]
                    chars = "".join(tokens[i + k]["ch"] for k in range(L))
                    feats = [feat_tag]
                    if "vert" in en_feats and lig_gn in vert_map:
                        lig_gn = vert_map[lig_gn]
                        feats.append("vert")
                    new_tokens.append({"ch": chars, "gn": lig_gn, "feats": feats})
                    i += L
                    matched = True
                    break
            if not matched:
                new_tokens.append(tokens[i])
                i += 1
        tokens = new_tokens

    vpal_adj = bundle.vpal_adj if (is_vert and "vpal" in en_feats) else {}
    vhal_adj = bundle.vhal_adj if (is_vert and "vhal" in en_feats) else {}
    vkrn_adj = bundle.vkrn_adj if (is_vert and "vkrn" in en_feats) else {}

    items: list[dict[str, Any]] = []
    if not is_vert:
        cursor_x = 0.0
        for tok in tokens:
            gn = tok["gn"]
            aw = float(hmtx.get(gn, (int(upem), 0))[0])
            gid = glyph_id_map.get(gn, -1)
            is_new = gid >= orig_glyph_count
            hl = _char_highlighted_by_item(tok["ch"], tok["feats"], is_new, highlight_item_id, ruler)
            items.append(
                {
                    "char": tok["ch"],
                    "glyph": gn,
                    "d": glyph_to_svg_d(font, gn),
                    "ox": round(cursor_x, 1),
                    "oy": 0.0,
                    "adv": round(aw, 1),
                    "box_w": round(aw, 1),
                    "box_h": round(upem, 1),
                    "features": tok["feats"],
                    "is_new": is_new,
                    "highlighted": hl,
                }
            )
            cursor_x += aw
        return {
            "direction": "horizontal",
            "upem": upem,
            "em_bottom": em_bottom,
            "vert_origin_y": vert_origin_y,
            "width": round(max(cursor_x, upem), 1),
            "height": round(upem, 1),
            "items": items,
        }

    cursor_y = 0.0
    for idx, tok in enumerate(tokens):
        gn = tok["gn"]
        v_adv = float(vmtx.get(gn, (int(upem), 0))[0]) if vmtx else upem
        aw = float(hmtx.get(gn, (int(upem), 0))[0])
        yp = 0
        ya = 0
        if gn in vhal_adj:
            yp += vhal_adj[gn][0]
            ya += vhal_adj[gn][1]
            tok["feats"] = [*tok["feats"], "vhal"]
        elif gn in vpal_adj:
            yp += vpal_adj[gn][0]
            ya += vpal_adj[gn][1]
            tok["feats"] = [*tok["feats"], "vpal"]

        krn_ya = 0
        if idx + 1 < len(tokens):
            krn_ya = vkrn_adj.get((gn, tokens[idx + 1]["gn"]), 0)
            if krn_ya:
                tok["feats"] = [*tok["feats"], "vkrn"]

        if gn not in bundle.origins:
            origin = vert_origin_y
            if "VORG" in font:
                origin = font["VORG"][gn]
            elif gn in vmtx:
                bounds = get_glyph_bounds(font, gn)
                if bounds:
                    origin = bounds[3] + vmtx[gn][1]
            bundle.origins[gn] = float(origin)
        eff_vadv = max(0, v_adv + ya + krn_ya)
        gid = glyph_id_map.get(gn, -1)
        is_new = gid >= orig_glyph_count
        hl = _char_highlighted_by_item(tok["ch"], tok["feats"], is_new, highlight_item_id, ruler)
        x_center_shift = (upem - aw) * 0.5 if abs(aw - upem) > 1.0 else 0.0
        items.append(
            {
                "char": tok["ch"],
                "glyph": gn,
                "d": glyph_to_svg_d(font, gn),
                "ox": round(x_center_shift, 1),
                "oy": round(cursor_y, 1),
                "origin": bundle.origins[gn],
                "yp": yp,
                "adv": round(eff_vadv, 1),
                "box_w": round(max(upem, aw), 1),
                "box_h": round(eff_vadv, 1),
                "features": tok["feats"],
                "is_new": is_new,
                "highlighted": hl,
            }
        )
        cursor_y += eff_vadv

    return {
        "direction": "vertical",
        "upem": upem,
        "em_bottom": em_bottom,
        "vert_origin_y": vert_origin_y,
        "width": round(max([upem, *(it["box_w"] for it in items)] if items else [upem]), 1),
        "height": round(max(cursor_y, upem), 1),
        "items": items,
    }


class RepairProject:
    """修字台独立状态与双档构建管理器。"""

    def __init__(self, background_verify_delay: float = 0.8) -> None:
        self._lock = threading.RLock()
        self.ruler: dict[str, Any] = load_default_ruler()
        self.background_verify_delay = background_verify_delay
        self.restore_undeclared_tables: bool = True  # O6: 测试可置 False 验证隐藏越界

        self.orig_bytes: bytes | None = None
        self._orig_font: TTFont | None = None
        self._orig_glyph_count: int = 0
        self._font_cache: dict[str, Any] = {}
        self.orig_path: str = ""
        self.file_name: str = ""
        self.font_info: dict[str, Any] = {}
        self.style_info: dict[str, Any] = {}
        self.findings: dict[str, dict[str, Any]] = {}
        self.recipe: dict[str, Any] = self._blank_recipe("standard")
        self._touched_params: dict[str, set[str]] = {}

        self._version: int = 0
        self._verify_status: str = "idle"  # idle / pending / running / passed / failed
        self._verify_timer: threading.Timer | None = None
        self._cached_bytes: bytes | None = None
        self._cached_ctx: RepairContext | None = None
        self._cached_report: dict[str, Any] | None = None
        self._cached_verify: dict[str, Any] | None = None
        self._dirty_unsaved: bool = False
        self._last_build_ms: float = 0.0
        self._last_verify_ms: float = 0.0

        # U4 撤销/重做栈
        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []

        # P6 预览缓存（原字体按 sha 缓存，修后字体按版本号缓存）
        self._orig_preview_bundle: _PreviewFontBundle | None = None
        self._after_preview_version: int = -1
        self._after_preview_bundle: _PreviewFontBundle | None = None
        self._solo_cache: dict[str, tuple[int, _PreviewFontBundle]] = {}

    def _blank_recipe(self, profile: str = "standard", hint: str = "") -> dict[str, Any]:
        prof = "handwriting" if profile == "handwriting" else "standard"
        items_cfg: dict[str, dict[str, Any]] = {}
        for item in ALL_REPAIR_ITEMS:
            cfg = copy.deepcopy(item.defaults.get(prof, {"enabled": False}))
            cfg["enabled"] = False
            items_cfg[item.id] = cfg
        return {
            "schema": "nekotype.repair.v1",
            "app": f"{APP_EN_NAME} {APP_VERSION}",
            "source_font_hint": hint,
            "profile": prof,
            "tolerance": 80 if prof == "handwriting" else 20,  # O5: 可调容差
            "items": items_cfg,
        }

    def _cancel_verify_timer(self) -> None:
        if self._verify_timer is not None:
            self._verify_timer.cancel()
            self._verify_timer = None

    def _push_undo_snapshot(self) -> None:
        snap = {
            "recipe": copy.deepcopy(self.recipe),
            "touched": {k: set(v) for k, v in self._touched_params.items()},
            "dirty": self._dirty_unsaved,
        }
        self._undo_stack.append(snap)
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _invalidate_cache(self, mark_dirty: bool = True, bump_version: bool = True) -> None:
        self._cancel_verify_timer()
        if bump_version:
            self._version += 1
        self._cached_bytes = None
        self._cached_ctx = None
        self._cached_report = None
        self._cached_verify = None
        self._after_preview_version = -1
        self._after_preview_bundle = None
        self._solo_cache.clear()
        self._verify_status = "pending" if self.has_any_enabled() else "passed"
        if mark_dirty:
            self._dirty_unsaved = self.has_any_enabled()

    def has_any_enabled(self) -> bool:
        items_cfg = self.recipe.get("items", {})
        return any(bool(cfg.get("enabled", False)) for cfg in items_cfg.values())

    def has_unsaved_changes(self) -> bool:
        with self._lock:
            return bool(self.orig_bytes and self._dirty_unsaved and self.has_any_enabled())

    def mark_exported(self, version: int | None = None) -> None:
        with self._lock:
            if version is None or self._version == version:
                self._dirty_unsaved = False

    def export_snapshot(self):
        with self._lock:
            data, name, report = self.export_font_bytes()
            return data, name, report, self.export_recipe_json(), self._version, self.orig_path

    def restore_verified(self):
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体")
            return self.import_recipe_json(self._verified_recipe)


    def _parse_readonly_font(self, raw_bytes: bytes) -> TTFont:
        return TTFont(io.BytesIO(raw_bytes), recalcTimestamp=False, recalcBBoxes=False)

    def load_font_bytes(self, raw_bytes: bytes, file_name: str = "font.ttf") -> dict[str, Any]:
        with self._lock:
            t0 = time.perf_counter()
            font = self._parse_readonly_font(raw_bytes)
            if "fvar" in font or "CFF2" in font:
                raise ValueError("修字台暂不支持可变字体（fvar / CFF2），请先导出静态实例。")
            if "head" not in font or "hmtx" not in font or "cmap" not in font:
                raise ValueError("无效的字体文件：缺少 head / hmtx / cmap 表。")

            # 临时用独立句柄做基本元信息、风格和体检（不反编译污染 self._orig_font）
            audit_font = self._parse_readonly_font(raw_bytes)
            font_info = get_font_basic_info(audit_font, file_name=file_name, font_bytes=raw_bytes)
            sha = font_info.get("sha256") or hashlib.sha256(raw_bytes).hexdigest()

            # P7: 命中 sha256 体检缓存时直接复用
            if sha in _FONT_AUDIT_CACHE:
                cached_style, cached_findings = _FONT_AUDIT_CACHE[sha]
                _FONT_AUDIT_CACHE.move_to_end(sha)
                style_info = copy.deepcopy(cached_style)
                findings = copy.deepcopy(cached_findings)
            else:
                style_info = detect_font_style(audit_font)
                findings = {}
                for item in ALL_REPAIR_ITEMS:
                    findings[item.id] = item.detect(audit_font, self.ruler).to_dict()
                _FONT_AUDIT_CACHE[sha] = (copy.deepcopy(style_info), copy.deepcopy(findings))
                if len(_FONT_AUDIT_CACHE) > _AUDIT_CACHE_LIMIT:
                    _FONT_AUDIT_CACHE.popitem(last=False)

            # 只有新字体完整体检成功后，才替换当前工作区。
            glyph_count = len(font.getGlyphOrder())
            self._cancel_verify_timer()
            self.orig_bytes = raw_bytes
            self._orig_font = font
            self._orig_glyph_count = glyph_count
            self._font_cache = {}
            self.file_name = file_name
            self.orig_path = ""
            self.font_info, self.style_info, self.findings = font_info, style_info, findings
            rec_profile = str(self.style_info.get("recommended", "standard"))
            self.recipe = self._blank_recipe(rec_profile, hint=file_name)
            self._touched_params = {}
            self._undo_stack.clear()
            self._redo_stack.clear()
            self._orig_preview_bundle = None
            self._dirty_unsaved = False
            self._invalidate_cache(mark_dirty=False, bump_version=True)

            # P7: 全项关闭时跳过构建与耗时核验，直接构造零改动静态状态
            self._run_fast_build_locked()
            self._last_build_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return self.get_state()

    def load_font_file(self, fpath: str) -> dict[str, Any]:
        p = Path(fpath)
        if not p.is_file():
            raise FileNotFoundError(f"找不到字体文件：{fpath}")
        if p.suffix.lower() not in (".ttf", ".otf"):
            raise ValueError("仅支持 .ttf / .otf 字体文件。")
        raw = p.read_bytes()
        with self._lock:
            self.load_font_bytes(raw, file_name=p.name)
            self.orig_path = str(p.resolve())
            return self.get_state()

    def load_demo_font(self) -> dict[str, Any]:
        raw = get_demo_font_bytes()
        return self.load_font_bytes(raw, "NekoDemoGothic.ttf")

    def set_profile(self, profile: str) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            prof = "handwriting" if profile == "handwriting" else "standard"
            self._push_undo_snapshot()
            old_prof = self.recipe.get("profile", "standard")
            self.recipe["profile"] = prof

            changed_params: list[dict[str, Any]] = []
            # 若用户没有手改过全局容差，则跟随新风格同步容差
            if "tolerance" not in self._touched_params.get("__global__", set()):
                old_tol = self.recipe.get("tolerance", 20)
                new_tol = 80 if prof == "handwriting" else 20
                if old_tol != new_tol:
                    self.recipe["tolerance"] = new_tol
                    changed_params.append({
                        "item_id": "__global__",
                        "title": "全局偏离容差",
                        "key": "tolerance",
                        "old": old_tol,
                        "new": new_tol,
                    })

            for item in ALL_REPAIR_ITEMS:
                cur_cfg = self.recipe["items"].setdefault(item.id, {"enabled": False})
                rec_defaults = item.defaults.get(prof, {})
                touched = self._touched_params.get(item.id, set())
                for k, v in rec_defaults.items():
                    if k == "enabled" or k in touched:
                        continue
                    old_v = cur_cfg.get(k)
                    if old_v != v:
                        cur_cfg[k] = copy.deepcopy(v)
                        if cur_cfg.get("enabled") or old_prof != prof:
                            changed_params.append({
                                "item_id": item.id,
                                "title": item.title,
                                "key": k,
                                "old": old_v,
                                "new": v,
                            })

            self._invalidate_cache(mark_dirty=self.has_any_enabled())
            self._run_fast_build_and_schedule_verify_locked()
            st = self.get_state()
            st["changed_params"] = changed_params
            return st

    def set_tolerance(self, tolerance: int) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            self._push_undo_snapshot()
            self.recipe["tolerance"] = max(0, min(300, int(tolerance)))
            self._touched_params.setdefault("__global__", set()).add("tolerance")
            self._invalidate_cache(mark_dirty=self.has_any_enabled())
            self._run_fast_build_and_schedule_verify_locked()
            return self.get_state()

    @staticmethod
    def _dependencies(item_id: str) -> list[str]:
        result = []
        def visit(key: str) -> None:
            for dep in REPAIR_ITEM_MAP[key].requires:
                if dep not in result:
                    result.append(dep)
                    visit(dep)
        visit(item_id)
        return result

    def get_recommended_plan(self) -> list[dict[str, Any]]:
        """U11: 返回逐项可勾选的推荐清单（含推荐理由，不直接修改工程开关）。"""
        with self._lock:
            if not self.orig_bytes:
                return []
            prof = self.recipe.get("profile", "standard")
            items_cfg = self.recipe["items"]
            plan: list[dict[str, Any]] = []
            for item in ALL_REPAIR_ITEMS:
                fd = self.findings.get(item.id, {})
                rec = False
                reason = fd.get("summary") or item.why
                if item.id in SAFE_RECOMMENDED_IDS and fd.get("need_fix", False):
                    rec = not (item.id == "gp.vkrn" and fd.get("already_exists", False))
                elif item.id == "gp.vpal" and prof == "handwriting" and fd.get("need_fix", False):
                    rec = True
                elif item.id in ("lg.dash", "lg.ellipsis") and prof == "standard" and fd.get("need_fix", False):
                    rec = True
                if rec:
                    plan.append({
                        "id": item.id,
                        "group": item.group,
                        "title": item.title,
                        "risk": item.risk,
                        "reason": reason,
                        "already_enabled": bool(items_cfg.get(item.id, {}).get("enabled", False)),
                        "selected": item.id in ("vm.create", "vm.blank_adv", "pu.v_wire"),
                    })
            return plan

    _effects = ("lg.exclaim", "lg.wave", "lg.ellipsis", "lg.dash", "pu.v_wire", "pu.v_gen", "pu.quote")

    def _effect_scope(self, key, cfg):
        if key == "lg.exclaim":
            return {"combos": [c for c in ALL_EXCLAIM_COMBOS if c in cfg.get("combos", [])]}
        if key in ("pu.v_wire", "pu.v_gen"):
            chars = cfg.get("only_chars", [])
            return {"only_chars": [ch for ch in self.ruler["punctuation"] if ch in chars]}
        return {}

    def favorite_effects(self):
        """Only known punctuation and effect IDs can leave the current recipe."""
        with self._lock:
            items = self.recipe.get("items", {})
            return {k: self._effect_scope(k, items[k]) for k in self._effects
                    if items.get(k, {}).get("enabled")}

    def recall_effects(self, effects):
        with self._lock:
            if not self.orig_bytes or not isinstance(effects, dict):
                raise ValueError("请先打开字体并记住常用效果。")
            patches = {}
            for key in self._effects:
                if key not in effects or self.recipe["items"][key].get("enabled"):
                    continue
                finding = self.findings[key]
                if not finding["need_fix"]:
                    continue
                cfg = effects[key]
                scope = self._effect_scope(key, cfg)
                affected = finding.get("affected_chars", [])
                if key == "lg.exclaim":
                    scope["combos"] = [c for c in scope["combos"] if c not in affected]
                    if not scope["combos"]:
                        continue
                if cfg.get("only_chars"):
                    scope["only_chars"] = [ch for ch in scope["only_chars"] if ch in affected]
                    if not scope["only_chars"]:
                        continue
                if key == "pu.v_gen":
                    scope["chars"] = {}
                patches[key] = scope
            if patches:
                self._push_undo_snapshot()
                for key, scope in patches.items():
                    self.recipe["items"][key].update(scope, enabled=True)
                self._invalidate_cache(mark_dirty=True)
                self._run_fast_build_and_schedule_verify_locked()
            return {**self.get_state(), "applied_effects": len(patches)}

    def apply_recommended(self, selected_ids: list[str] | None = None) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            ids = selected_ids if selected_ids is not None else [i["id"] for i in self.get_recommended_plan()]
            if not ids:
                return self.get_state()
            if any(key not in REPAIR_ITEM_MAP for key in ids):
                raise ValueError("存在未知选项，请重新选择")
            self._push_undo_snapshot()
            for key in ids:
                for dep in [key, *self._dependencies(key)]:
                    self.recipe["items"][dep]["enabled"] = True

            self._invalidate_cache(mark_dirty=True)
            self._run_fast_build_and_schedule_verify_locked()
            return self.get_state()

    def reset_all_items(self) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            self._push_undo_snapshot()
            prof = self.recipe.get("profile", "standard")
            self.recipe = self._blank_recipe(prof, hint=self.file_name)
            self._touched_params = {}
            self._dirty_unsaved = False
            self._invalidate_cache(mark_dirty=False)
            self._run_fast_build_locked()
            return self.get_state()

    def set_item(
        self,
        item_id: str,
        patch: dict[str, Any],
        auto_enable_deps: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            item = REPAIR_ITEM_MAP.get(item_id)
            if not item:
                raise ValueError(f"未知的修改项：{item_id}")

            items_cfg = self.recipe["items"]
            if patch.get("enabled") is True and item.requires:
                missing = [dep for dep in self._dependencies(item_id) if not items_cfg.get(dep, {}).get("enabled", False)]
                if missing and not auto_enable_deps:
                    return {
                        "ok": False,
                        "needs_deps": True,
                        "item_id": item_id,
                        "missing_deps": missing,
                        "missing_titles": [REPAIR_ITEM_MAP[d].title for d in missing if d in REPAIR_ITEM_MAP],
                    }

            self._push_undo_snapshot()
            if patch.get("enabled") is True and item.requires and auto_enable_deps:
                for dep in self._dependencies(item_id):
                    items_cfg.setdefault(dep, {})["enabled"] = True

            cur_cfg = items_cfg.setdefault(item_id, {"enabled": False})
            touched = self._touched_params.setdefault(item_id, set())
            for k, v in patch.items():
                cur_cfg[k] = copy.deepcopy(v)
                if k != "enabled":
                    touched.add(k)

            # U3: 级联关闭下游项时不悄悄关闭，返回完整清单供前端提示 + 提供撤销
            auto_disabled: list[dict[str, str]] = []
            if patch.get("enabled") is False:
                changed_flag = True
                while changed_flag:
                    changed_flag = False
                    for other in ALL_REPAIR_ITEMS:
                        if (
                            items_cfg.get(other.id, {}).get("enabled", False)
                            and any(not items_cfg.get(dep, {}).get("enabled", False) for dep in other.requires)
                        ):
                            items_cfg[other.id]["enabled"] = False
                            auto_disabled.append({"id": other.id, "title": other.title})
                            changed_flag = True

            self._invalidate_cache(mark_dirty=True)
            self._run_fast_build_and_schedule_verify_locked()
            st = self.get_state()
            st["auto_disabled"] = auto_disabled
            return {"ok": True, "auto_disabled": auto_disabled, "state": st}

    def _move_history(self, source, target):
        target.append({
            "recipe": copy.deepcopy(self.recipe),
            "touched": {k: set(v) for k, v in self._touched_params.items()},
            "dirty": self._dirty_unsaved,
        })
        snap = source.pop()
        self.recipe = snap["recipe"]
        self._touched_params = snap["touched"]
        self._invalidate_cache(mark_dirty=self.has_any_enabled())
        self._run_fast_build_and_schedule_verify_locked(history_move=(source, target, snap))
        return self.get_state()

    def undo(self) -> dict[str, Any]:
        with self._lock:
            if not self._undo_stack or not self.orig_bytes:
                raise ValueError("没有可撤销的修字操作。")
            return self._move_history(self._undo_stack, self._redo_stack)

    def redo(self) -> dict[str, Any]:
        with self._lock:
            if not self._redo_stack or not self.orig_bytes:
                raise ValueError("没有可重做的修字操作。")
            return self._move_history(self._redo_stack, self._undo_stack)

    def _make_context(self, font: TTFont, prof_override: str | None = None) -> RepairContext:
        prof = prof_override or self.recipe.get("profile", "standard")
        mode = "ink_center" if prof == "handwriting" else "hhea_mid"
        y_top, y_info = compute_vert_origin_y(font, baseline_mode=mode, style_info=self.style_info)
        default_tol = 80 if prof == "handwriting" else 20
        tol = int(self.recipe.get("tolerance", default_tol))
        return RepairContext(
            profile=prof,
            vert_origin_y=y_top,
            vert_origin_info=y_info,
            ruler=self.ruler,
            tolerance_1000=tol,
            font_cache=self._font_cache,
        )

    def _compile_bytes_for_config(
        self,
        cfg_map: dict[str, dict[str, Any]],
        enabled_items: list[RepairItem],
    ) -> tuple[bytes, RepairContext]:
        assert self.orig_bytes is not None
        assert self._orig_font is not None
        if not enabled_items:
            ctx = self._make_context(self._orig_font)
            return self.orig_bytes, ctx

        font = self._parse_readonly_font(self.orig_bytes)
        ctx = self._make_context(font)

        tsb_cfg = cfg_map.get("vm.tsb", {})
        if tsb_cfg.get("enabled"):
            tsb_mode = str(tsb_cfg.get("baseline_mode", "hhea_mid"))
            y_top, y_info = compute_vert_origin_y(font, baseline_mode=tsb_mode, style_info=self.style_info)
            ctx.vert_origin_y = y_top
            ctx.vert_origin_info = y_info

        # O5: 按 RepairItem.stage 自动划分字形/OT 阶段与后置收尾阶段
        for item in enabled_items:
            if item.stage != "post_ot":
                item.apply(font, cfg_map.get(item.id, {}), ctx)

        if any([ctx.vert_map, ctx.wave_liga_map, ctx.fallback_vert_map, ctx.slant_map, ctx.dlig_also_liga_map, ctx.dlig_map]):
            apply_gsub_incremental(
                font,
                vert_map=ctx.vert_map or None,
                wave_liga_map=ctx.wave_liga_map or None,
                fallback_vert_map=ctx.fallback_vert_map or None,
                slant_map=ctx.slant_map or None,
                dlig_map=ctx.dlig_map or None,
                dlig_also_liga_map=ctx.dlig_also_liga_map or None,
            )
        if any([ctx.vpal_map, ctx.vhal_map, ctx.vkrn_pairs]):
            apply_gpos_incremental(
                font,
                vpal_map=ctx.vpal_map or None,
                vhal_map=ctx.vhal_map or None,
                vkrn_pairs=ctx.vkrn_pairs or None,
            )

        for item in enabled_items:
            if item.stage == "post_ot":
                item.apply(font, cfg_map.get(item.id, {}), ctx)

        # O6: 测试可关闭 restore_undeclared_tables，平时保留未声明原表字节以保证逐字节零差异
        if self.restore_undeclared_tables:
            declared_tables: set[str] = set()
            removed_tables: set[str] = set()
            allow_new_glyphs = False
            for item in enabled_items:
                fp = item.footprint(self._orig_font, cfg_map.get(item.id, {}), ctx)
                declared_tables |= fp.tables | fp.may_add_tables | fp.may_remove_tables
                removed_tables |= fp.may_remove_tables
                allow_new_glyphs = allow_new_glyphs or fp.allow_new_glyphs
            for tag in list(self._orig_font.keys()):
                if tag in ("GlyphOrder", "head", "loca", "maxp", "post", "hhea", "vhea", "hmtx", "vmtx"):
                    continue
                if tag in ("glyf", "CFF "):
                    if allow_new_glyphs or tag in declared_tables:
                        continue
                if tag in removed_tables and tag not in font:
                    continue
                if tag not in declared_tables and tag in font:
                    raw_tbl = DefaultTable(tag)
                    raw_tbl.data = self._orig_font.getTableData(tag)
                    font.tables[tag] = raw_tbl
                    if tag == "glyf" and "loca" in self._orig_font:
                        raw_loca = DefaultTable("loca")
                        raw_loca.data = self._orig_font.getTableData("loca")
                        font.tables["loca"] = raw_loca

        out = io.BytesIO()
        font.save(out)
        return out.getvalue(), ctx

    def _run_fast_build_locked(self) -> None:
        """快速档（P2）：构建字节与快速报告，不阻塞在全量核验。"""
        assert self.orig_bytes is not None
        assert self._orig_font is not None
        t0 = time.perf_counter()
        cfg_map = self.recipe["items"]
        enabled_items = [it for it in ALL_REPAIR_ITEMS if cfg_map.get(it.id, {}).get("enabled", False)]
        new_bytes, ctx = self._compile_bytes_for_config(cfg_map, enabled_items)
        self._cached_bytes = new_bytes
        self._cached_ctx = ctx
        if not enabled_items:
            self._verify_status = "passed"
            self._verified_recipe = self.export_recipe_json()
            verify_res = {
                "passed": True,
                "errors": [],
                "diff": {
                    "added_tables": [],
                    "removed_tables": [],
                    "changed_tables": [],
                    "added_glyphs": [],
                    "added_gids": [],
                    "modified_glyphs": [],
                    "changed_hmtx": [],
                    "changed_vmtx": [],
                    "changed_tsb": [],
                    "changed_vadv": [],
                    "changed_hhea_fields": [],
                    "changed_vhea_fields": [],
                    "changed_os2_fields": [],
                    "changed_head_fields": [],
                    "changed_cmap_cps": [],
                    "sfnt_checksum_ok": True,
                },
                "summary": "全部修改项关闭：逐字节保持原字体不变 ✓",
            }
            self._cached_verify = verify_res
            self._cached_report = build_repair_report(
                self.orig_bytes,
                ALL_REPAIR_ITEMS,
                cfg_map,
                ctx,
                verify_res,
                orig_font=self._orig_font,
            )
        else:
            self._verify_status = "pending"
            self._cached_verify = None
            self._cached_report = build_fast_repair_report(
                self._orig_font,
                ALL_REPAIR_ITEMS,
                cfg_map,
                ctx,
                has_any_enabled=True,
                verify_status="pending",
            )
        self._last_build_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def _run_fast_build_and_schedule_verify_locked(self, *, history_move=None) -> None:
        try:
            self._run_fast_build_locked()
        except Exception:
            rollback = self._undo_stack if history_move is None else history_move[1]
            if rollback:
                if history_move is not None:
                    history_move[0].append(history_move[2])
                previous = rollback.pop()
                self.recipe = previous["recipe"]
                self._touched_params = previous["touched"]
                self._dirty_unsaved = previous.get("dirty", self.has_any_enabled())
                self._invalidate_cache(mark_dirty=False)
                self._run_fast_build_locked()
                self._ensure_full_verified_locked()
            raise
        if not self.has_any_enabled():
            return
        if self.background_verify_delay <= 0:
            return
        target_ver = self._version
        self._cancel_verify_timer()
        timer = threading.Timer(self.background_verify_delay, self._run_background_verify, args=(target_ver,))
        timer.daemon = True
        self._verify_timer = timer
        timer.start()

    def _run_background_verify(self, target_version: int) -> None:
        try:
            self._verify_version(target_version)
        except Exception as exc:
            with self._lock:
                if self._version == target_version and self._verify_status == "running":
                    self._verify_status = "failed"
                    self._cached_report["verify"] = {
                        "passed": False, "status": "failed",
                        "errors": ["核验中断，请重新检查或恢复上次通过的方案：" + type(exc).__name__],
                    }

    def _verify_version(self, target_version: int) -> None:
        """P3: 后台线程带版本号运行完整核验，无锁比对后按 CAS 写回状态。"""
        with self._lock:
            if self._version != target_version or self.orig_bytes is None or self._cached_bytes is None:
                return
            self._verify_status = "running"
            orig_bytes = self.orig_bytes
            orig_font = self._orig_font
            new_bytes = self._cached_bytes
            cfg_snapshot = copy.deepcopy(self.recipe["items"])
            enabled_items = [it for it in ALL_REPAIR_ITEMS if cfg_snapshot.get(it.id, {}).get("enabled", False)]
            ctx_snapshot = copy.copy(self._cached_ctx) if self._cached_ctx is not None else self._make_context(orig_font)
            ctx_snapshot.item_notes = copy.deepcopy(ctx_snapshot.item_notes)
            ctx_snapshot.added_glyph_meta = copy.deepcopy(ctx_snapshot.added_glyph_meta)

        t0 = time.perf_counter()
        dummy_font = self._parse_readonly_font(new_bytes)
        verify_res = verify_repair_footprint(
            orig_bytes,
            new_bytes,
            enabled_items,
            cfg_snapshot,
            dummy_font,
            ctx_snapshot,
            orig_font=orig_font,
        )
        full_report = build_repair_report(
            orig_bytes,
            ALL_REPAIR_ITEMS,
            cfg_snapshot,
            ctx_snapshot,
            verify_res,
            orig_font=orig_font,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        with self._lock:
            if self._version != target_version:
                return
            self._cached_verify = verify_res
            self._cached_report = full_report
            self._verify_status = "passed" if verify_res["passed"] else "failed"
            if verify_res["passed"]:
                self._verified_recipe = self.export_recipe_json()
            self._last_verify_ms = elapsed_ms

    def _ensure_full_verified_locked(self) -> None:
        """同步保证当前版本的完整核验与完整报告已就绪（供 build_repaired_bytes / export 使用）。"""
        assert self.orig_bytes is not None
        assert self._orig_font is not None
        if self._cached_bytes is None or self._cached_ctx is None:
            self._run_fast_build_locked()
        if self._cached_verify is not None and self._cached_report is not None and self._cached_report.get("mode") == "full":
            return

        self._cancel_verify_timer()
        t0 = time.perf_counter()
        cfg_map = self.recipe["items"]
        enabled_items = [it for it in ALL_REPAIR_ITEMS if cfg_map.get(it.id, {}).get("enabled", False)]
        assert self._cached_bytes is not None
        assert self._cached_ctx is not None
        parsed_new = self._parse_readonly_font(self._cached_bytes)
        verify_res = verify_repair_footprint(
            self.orig_bytes,
            self._cached_bytes,
            enabled_items,
            cfg_map,
            parsed_new,
            self._cached_ctx,
            orig_font=self._orig_font,
        )
        full_report = build_repair_report(
            self.orig_bytes,
            ALL_REPAIR_ITEMS,
            cfg_map,
            self._cached_ctx,
            verify_res,
            orig_font=self._orig_font,
        )
        self._cached_verify = verify_res
        self._cached_report = full_report
        self._verify_status = "passed" if verify_res["passed"] else "failed"
        if verify_res["passed"]:
            self._verified_recipe = self.export_recipe_json()
        self._last_verify_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def build_repaired_bytes(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if force:
                self._cached_bytes = None
                self._cached_verify = None
            self._ensure_full_verified_locked()
            return {
                "passed": bool(self._cached_verify and self._cached_verify["passed"]),
                "report": self._cached_report,
                "byte_size": len(self._cached_bytes or b""),
            }

    def export_font_bytes(self) -> tuple[bytes, str, dict[str, Any]]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("尚未打开字体文件。")
            self._ensure_full_verified_locked()
            assert self._cached_verify is not None
            assert self._cached_bytes is not None
            assert self._cached_report is not None
            if not self._cached_verify["passed"]:
                errs = "；".join(self._cached_verify.get("errors", [])[:4])
                raise ValueError(f"改动范围核验未通过，拒绝导出：{errs}")

            src_path = Path(self.file_name or "repaired.ttf")
            stem = src_path.stem or "repaired"
            ext = ".otf" if self.font_info.get("font_format") == "otf" else ".ttf"
            out_name = f"{stem}_整修{ext}" if self.has_any_enabled() else f"{stem}{ext}"
            return self._cached_bytes, out_name, self._cached_report

    def export_recipe_json(self) -> str:
        with self._lock:
            return json.dumps(self.recipe, ensure_ascii=False, indent=2)

    def import_recipe_json(self, raw_json: str) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体后再导入配方。")
            data = json.loads(raw_json)
            if not isinstance(data, dict) or data.get("schema") != "nekotype.repair.v1":
                raise ValueError("不是有效的修字台配方（需 nekotype.repair.v1）。")
            prof = "handwriting" if data.get("profile") == "handwriting" else "standard"
            base = self._blank_recipe(prof, hint=self.file_name)
            if "tolerance" in data:
                base["tolerance"] = int(data["tolerance"])
            in_items = data.get("items", {})
            if isinstance(in_items, dict):
                for item_id, cfg in in_items.items():
                    if item_id in base["items"] and isinstance(cfg, dict):
                        base["items"][item_id].update(copy.deepcopy(cfg))
            for key, cfg in base["items"].items():
                if cfg.get("enabled"):
                    missing = [d for d in self._dependencies(key) if not base["items"][d].get("enabled")]
                    if missing:
                        raise ValueError("配方缺少前置项：" + "、".join(missing))
            self._push_undo_snapshot()
            self._touched_params = {}
            self.recipe = base
            self._invalidate_cache(mark_dirty=True)
            self._run_fast_build_and_schedule_verify_locked()
            return self.get_state()

    def _get_orig_preview_bundle_locked(self) -> _PreviewFontBundle:
        if self._orig_preview_bundle is None:
            assert self.orig_bytes is not None
            # 预览专用字体句柄，防止与只读 self._orig_font 共享反编译状态
            ro = self._parse_readonly_font(self.orig_bytes)
            self._orig_preview_bundle = _PreviewFontBundle(ro)
        return self._orig_preview_bundle

    def _get_after_preview_bundle_locked(self, solo_item_id: str | None = None) -> _PreviewFontBundle:
        if solo_item_id and solo_item_id in REPAIR_ITEM_MAP:
            cached = self._solo_cache.get(solo_item_id)
            if cached and cached[0] == self._version:
                return cached[1]
            # 仅启用当前项（及其必需依赖）构造临时预览
            solo_cfg_map = copy.deepcopy(self.recipe["items"])
            for k in solo_cfg_map:
                solo_cfg_map[k]["enabled"] = False
            for dep in self._dependencies(solo_item_id):
                solo_cfg_map.setdefault(dep, {})["enabled"] = True
            solo_cfg_map.setdefault(solo_item_id, {})["enabled"] = True
            enabled_solo = [it for it in ALL_REPAIR_ITEMS if solo_cfg_map.get(it.id, {}).get("enabled", False)]
            solo_bytes, _ = self._compile_bytes_for_config(solo_cfg_map, enabled_solo)
            bundle = _PreviewFontBundle(self._parse_readonly_font(solo_bytes))
            self._solo_cache[solo_item_id] = (self._version, bundle)
            return bundle

        if self._cached_bytes is None:
            self._run_fast_build_locked()
        if self._after_preview_bundle is None or self._after_preview_version != self._version:
            assert self._cached_bytes is not None
            self._after_preview_bundle = _PreviewFontBundle(self._parse_readonly_font(self._cached_bytes))
            self._after_preview_version = self._version
        return self._after_preview_bundle

    def preview_text(
        self,
        text: str,
        direction: str = "vertical",
        features: dict[str, bool] | None = None,
        highlight_item_id: str | None = None,
        solo_item_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("尚未打开字体文件。")
            feats = features if features is not None else {
                "vert": True,
                "liga": True,
                "dlig": True,
                "salt": False,
                "ss01": False,
                "vpal": True,
                "vhal": True,
                "vkrn": True,
            }
            if len(text) > 500:
                raise ValueError("请截取 500 字以内的台词预览")
            orig_bundle = self._get_orig_preview_bundle_locked()
            after_bundle = self._get_after_preview_bundle_locked(solo_item_id=solo_item_id)

            before_svg = _layout_preview_svg(
                orig_bundle,
                text,
                direction,
                feats,
                self._orig_glyph_count,
                self.ruler,
                highlight_item_id=highlight_item_id,
            )
            after_svg = _layout_preview_svg(
                after_bundle,
                text,
                direction,
                feats,
                self._orig_glyph_count,
                self.ruler,
                highlight_item_id=highlight_item_id,
            )
            def signatures(layout):
                return [(row["glyph"], row["d"], row["adv"], row.get("origin"), row.get("yp"))
                        for row in layout["items"] for _ in row["char"]]

            def changed(left, right):
                return list(dict.fromkeys(ch for ch, a, b in zip(text, signatures(left), signatures(right)) if a != b))

            basic = {tag: tag == "vert" for tag in ("vert", "liga", "dlig", "salt", "ss01", "vpal", "vhal", "vkrn")}
            check = {"selected": changed(before_svg, after_svg)}
            if orig_bundle is after_bundle:
                check["basic"] = []
            else:
                check["basic"] = changed(*[
                    _layout_preview_svg(bundle, text, direction, basic, self._orig_glyph_count, self.ruler)
                    for bundle in (orig_bundle, after_bundle)
                ])
            upem = orig_bundle.upem
            abnormal = []
            for ch in dict.fromkeys(text):
                glyph = orig_bundle.cmap.get(ord(ch))
                if glyph and glyph in orig_bundle.vmtx:
                    adv = orig_bundle.vmtx[glyph][0]
                    width = orig_bundle.hmtx.get(glyph, (0, 0))[0]
                    if width >= upem * 0.85 and not upem * 0.85 <= adv <= upem * 1.15:
                        abnormal.append(ch)
            return {
                "version": self._version,
                "check": check,
                "abnormal": abnormal,
                "missing": list(dict.fromkeys(c for c in text if not c.isspace() and ord(c) not in orig_bundle.cmap)),
                "text": text,
                "direction": direction,
                "features": feats,
                "solo_item_id": solo_item_id,
                "highlight_item_id": highlight_item_id,
                "before": before_svg,
                "after": after_svg,
            }

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            loaded = self.orig_bytes is not None
            items_meta: list[dict[str, Any]] = []
            for item in ALL_REPAIR_ITEMS:
                cfg = self.recipe["items"].get(item.id, {"enabled": False})
                items_meta.append(
                    {
                        "id": item.id,
                        "group": item.group,
                        "title": item.title,
                        "what": item.what,
                        "why": item.why,
                        "risk": item.risk,
                        "stage": item.stage,
                        "sample_text": item.sample_text,
                        "modifies_original_outlines": item.modifies_original_outlines,
                        "requires": list(item.requires),
                        "finding": self.findings.get(item.id, {}),
                        "config": cfg,
                        "defaults": item.defaults,
                    }
                )

            return {
                "loaded": loaded,
                "export_family": (self._cached_ctx.item_notes.get("nm.rename", {}).get("family")
                                  if self._cached_ctx else None) or self.font_info.get("family", ""),
                "combos": ALL_EXCLAIM_COMBOS,
                "file_name": self.file_name,
                "orig_path": self.orig_path,
                "font_info": self.font_info,
                "style_info": self.style_info,
                "profile": self.recipe.get("profile", "standard"),
                "tolerance": int(self.recipe.get("tolerance", 20)),
                "version": self._version,
                "verify_status": self._verify_status,
                "last_build_ms": self._last_build_ms,
                "last_verify_ms": self._last_verify_ms,
                "can_undo": len(self._undo_stack) > 0,
                "can_redo": len(self._redo_stack) > 0,
                "groups_order": list(REPAIR_GROUPS_ORDER),
                "items": items_meta,
                "report": self._cached_report,
                "has_unsaved_changes": bool(loaded and self._dirty_unsaved and self.has_any_enabled()),
                "any_enabled": self.has_any_enabled(),
                "presets": DEFAULT_PREVIEW_PRESETS,
                "punct_chars": list(self.ruler.get("punctuation", {}).keys()),
                "slot_labels": dict(SLOT_LABELS),
                "exclaim_combos": list(ALL_EXCLAIM_COMBOS),
            }
