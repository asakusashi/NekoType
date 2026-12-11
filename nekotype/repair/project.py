"""
修字台独立状态容器与构建管线（RepairProject）
严格遵循《修字台设计意见稿》：
- 与 StitchProject 完全隔离（独立状态、独立 API、独立 *.nekorepair.json 配方）
- 打开字体时所有修改项默认关闭；零启用时导出与原字体逐字节完全一致
- 风格切换只更新未手动改过的推荐参数，绝不重置用户开关
- 依赖检查（如 lg.slant_lig 依赖 lg.slant 与 lg.exclaim）
- 轻量级 FontTools 本地 SVG 排版预览（运行时不依赖 uharfbuzz）
"""

from __future__ import annotations

import copy
import io
import json
import threading
from pathlib import Path
from typing import Any

from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

from nekotype import APP_EN_NAME, APP_VERSION
from nekotype.repair.base import RepairContext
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
from nekotype.repair.report import build_repair_report
from nekotype.repair.ruler import SLOT_LABELS, load_default_ruler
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

# 默认开启“推荐设置”时的安全低/中风险推荐条目（绝不自动启用改动原字形的高风险条目）
SAFE_RECOMMENDED_IDS: tuple[str, ...] = (
    "vm.create",
    "vm.vhea_sign",
    "vm.blank_adv",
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


def _read_gpos_single_adjustments(font: TTFont, feature_tag: str) -> dict[str, tuple[int, int]]:
    """从 GPOS SinglePos 读取 yPlacement / yAdvance（供纯 Python 预览使用）。"""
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
    """从 GPOS PairPos 读取 vkrn YAdvance 调整值（供纯 Python 预览使用）。"""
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


def _build_greedy_lig_map(font: TTFont, enabled_features: set[str]) -> dict[tuple[str, ...], tuple[str, str]]:
    """汇总激活的连字表并记录触发该连字的 feature 标签。"""
    merged: dict[tuple[str, ...], tuple[str, str]] = {}
    for tag in ("liga", "dlig"):
        if tag not in enabled_features:
            continue
        for seq, target in read_ligature_map(font, tag).items():
            merged[seq] = (target, tag)
    return merged


def _layout_preview_svg(
    font: TTFont,
    text: str,
    direction: str,
    features: dict[str, bool],
    orig_glyph_set: set[str],
) -> dict[str, Any]:
    """使用 FontTools 轻量模拟横排/竖排整形与 SVG 路径输出（不调用 uharfbuzz）。"""
    upem = float(font["head"].unitsPerEm)
    hhea = font["hhea"]
    vhea = font["vhea"] if "vhea" in font else None
    hmtx = font["hmtx"].metrics
    vmtx = font["vmtx"].metrics if "vmtx" in font else {}
    cmap = font.getBestCmap() or {}

    if vhea is not None:
        h_mid = (float(hhea.ascent) + float(hhea.descent)) / 2.0
        vert_origin_y = h_mid + 0.5 * upem
    else:
        vert_origin_y = (float(hhea.ascent) + float(hhea.descent)) / 2.0 + 0.5 * upem
    em_bottom = vert_origin_y - upem

    is_vert = direction == "vertical"
    en_feats: set[str] = set()
    if is_vert and features.get("vert", True):
        en_feats.add("vert")
    for tag in ("liga", "dlig", "salt", "ss01", "vpal", "vhal", "vkrn"):
        if features.get(tag, True):
            en_feats.add(tag)

    # 读取 GSUB：按设计稿 Lookup 顺序依次替换
    vert_map = read_single_subst_map(font, "vert") if "vert" in en_feats else {}
    salt_map = read_single_subst_map(font, "salt") if "salt" in en_feats else {}
    ss01_map = read_single_subst_map(font, "ss01") if "ss01" in en_feats else {}
    slant_map = {**ss01_map, **salt_map}
    lig_map = _build_greedy_lig_map(font, en_feats)

    tokens: list[dict[str, Any]] = []
    for ch in text:
        gn = cmap.get(ord(ch), ".notdef")
        tokens.append({"ch": ch, "gn": gn, "feats": []})

    # 1. 基础 vert（保留单字替换，但若后接波浪连字，允许 wave_liga 在第 ② 步先跑或由两个映射覆盖）
    if "vert" in en_feats:
        for tok in tokens:
            rep = vert_map.get(tok["gn"])
            if rep and rep != tok["gn"]:
                tok["gn"] = rep
                tok["feats"].append("vert")

    # 2. salt / ss01 替换
    if slant_map:
        for tok in tokens:
            rep = slant_map.get(tok["gn"])
            if rep and rep != tok["gn"]:
                tok["gn"] = rep
                tok["feats"].append("salt/ss01")

    # 3. 贪心最长优先连字匹配（5 -> 4 -> 3 -> 2）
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
                    # 第 ③ 步兜底 vert：如果横排连字后仍在竖排且 vert_map 中存在目标，再次转为竖排变体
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

    # 4. 读取 GPOS 竖排调整（仅竖排模式）
    vpal_adj = _read_gpos_single_adjustments(font, "vpal") if (is_vert and "vpal" in en_feats) else {}
    vhal_adj = _read_gpos_single_adjustments(font, "vhal") if (is_vert and "vhal" in en_feats) else {}
    vkrn_adj = _read_gpos_vkrn_pairs(font) if (is_vert and "vkrn" in en_feats) else {}

    # 5. 生成 SVG 绘制坐标
    items: list[dict[str, Any]] = []
    if not is_vert:
        cursor_x = 0.0
        for tok in tokens:
            gn = tok["gn"]
            aw = float(hmtx.get(gn, (int(upem), 0))[0])
            d = glyph_to_svg_d(font, gn)
            items.append(
                {
                    "char": tok["ch"],
                    "glyph": gn,
                    "d": d,
                    "ox": round(cursor_x, 1),
                    "oy": 0.0,
                    "adv": round(aw, 1),
                    "box_w": round(aw, 1),
                    "box_h": round(upem, 1),
                    "features": tok["feats"],
                    "is_new": gn not in orig_glyph_set,
                }
            )
            cursor_x += aw
        total_w = max(cursor_x, upem)
        return {
            "direction": "horizontal",
            "upem": upem,
            "em_bottom": em_bottom,
            "vert_origin_y": vert_origin_y,
            "width": round(total_w, 1),
            "height": round(upem, 1),
            "items": items,
        }

    # 竖排布局：y 向下为正的展示坐标系，每格水平居于 0..upem，基线变换由前端绘制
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
        elif gn in vpal_adj:
            yp += vpal_adj[gn][0]
            ya += vpal_adj[gn][1]

        krn_ya = 0
        if idx + 1 < len(tokens):
            krn_ya = vkrn_adj.get((gn, tokens[idx + 1]["gn"]), 0)
            if krn_ya:
                tok["feats"] = [*tok["feats"], "vkrn"]

        eff_vadv = max(0.25 * upem, v_adv + ya + krn_ya)
        # 在前端局部格坐标中，字体 y 原点位于 cell_y + vert_origin_y - yp
        d = glyph_to_svg_d(font, gn)
        x_center_shift = (upem - aw) * 0.5 if abs(aw - upem) > 1.0 else 0.0
        items.append(
            {
                "char": tok["ch"],
                "glyph": gn,
                "d": d,
                "ox": round(x_center_shift, 1),
                "oy": round(cursor_y, 1),
                "yp": yp,
                "adv": round(eff_vadv, 1),
                "box_w": round(max(upem, aw), 1),
                "box_h": round(eff_vadv, 1),
                "features": tok["feats"],
                "is_new": gn not in orig_glyph_set,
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
    """修字台独立状态与构建管理器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.ruler: dict[str, Any] = load_default_ruler()
        self.orig_bytes: bytes | None = None
        self.orig_path: str = ""
        self.file_name: str = ""
        self.font_info: dict[str, Any] = {}
        self.style_info: dict[str, Any] = {}
        self.findings: dict[str, dict[str, Any]] = {}
        self.recipe: dict[str, Any] = self._blank_recipe("standard")
        self._touched_params: dict[str, set[str]] = {}
        self._cached_bytes: bytes | None = None
        self._cached_report: dict[str, Any] | None = None
        self._cached_verify: dict[str, Any] | None = None
        self._dirty_unsaved: bool = False

    def _blank_recipe(self, profile: str = "standard", hint: str = "") -> dict[str, Any]:
        prof = "handwriting" if profile == "handwriting" else "standard"
        items_cfg: dict[str, dict[str, Any]] = {}
        for item in ALL_REPAIR_ITEMS:
            cfg = copy.deepcopy(item.defaults.get(prof, {"enabled": False}))
            cfg["enabled"] = False  # 强制默认全部关闭
            items_cfg[item.id] = cfg
        return {
            "schema": "nekotype.repair.v1",
            "app": f"{APP_EN_NAME} {APP_VERSION}",
            "source_font_hint": hint,
            "profile": prof,
            "items": items_cfg,
        }

    def _invalidate_cache(self, mark_dirty: bool = True) -> None:
        self._cached_bytes = None
        self._cached_report = None
        self._cached_verify = None
        if mark_dirty:
            self._dirty_unsaved = self.has_any_enabled()

    def has_any_enabled(self) -> bool:
        items_cfg = self.recipe.get("items", {})
        return any(bool(cfg.get("enabled", False)) for cfg in items_cfg.values())

    def has_unsaved_changes(self) -> bool:
        with self._lock:
            return bool(self.orig_bytes and self._dirty_unsaved and self.has_any_enabled())

    def mark_exported(self) -> None:
        with self._lock:
            self._dirty_unsaved = False

    def _parse_readonly_font(self, raw_bytes: bytes) -> TTFont:
        return TTFont(io.BytesIO(raw_bytes), recalcTimestamp=False, recalcBBoxes=False)

    def load_font_bytes(self, raw_bytes: bytes, file_name: str = "font.ttf") -> dict[str, Any]:
        with self._lock:
            font = self._parse_readonly_font(raw_bytes)
            if "fvar" in font or "CFF2" in font:
                raise ValueError("修字台暂不支持可变字体（fvar / CFF2），请先导出静态实例。")
            if "head" not in font or "hmtx" not in font or "cmap" not in font:
                raise ValueError("无效的字体文件：缺少 head / hmtx / cmap 表。")

            self.orig_bytes = raw_bytes
            self.file_name = file_name
            if not file_name or file_name == "NekoDemoGothic.ttf":
                self.orig_path = ""
            self.font_info = get_font_basic_info(font, file_name=file_name, font_bytes=raw_bytes)
            self.style_info = detect_font_style(font)
            rec_profile = str(self.style_info.get("recommended", "standard"))

            self.findings = {}
            for item in ALL_REPAIR_ITEMS:
                fd = item.detect(font, self.ruler)
                self.findings[item.id] = fd.to_dict()

            self.recipe = self._blank_recipe(rec_profile, hint=file_name)
            self._touched_params = {}
            self._dirty_unsaved = False
            self._invalidate_cache(mark_dirty=False)
            self._ensure_built_locked()
            return self.get_state()

    def load_font_file(self, fpath: str) -> dict[str, Any]:
        p = Path(fpath)
        if not p.is_file():
            raise FileNotFoundError(f"找不到字体文件：{fpath}")
        if p.suffix.lower() not in (".ttf", ".otf"):
            raise ValueError("仅支持 .ttf / .otf 字体文件。")
        raw = p.read_bytes()
        state = self.load_font_bytes(raw, file_name=p.name)
        with self._lock:
            self.orig_path = str(p.resolve())
        return self.get_state()

    def load_demo_font(self) -> dict[str, Any]:
        raw = get_demo_font_bytes()
        with self._lock:
            self.orig_path = ""
        return self.load_font_bytes(raw, "NekoDemoGothic.ttf")

    def set_profile(self, profile: str) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            prof = "handwriting" if profile == "handwriting" else "standard"
            self.recipe["profile"] = prof
            for item in ALL_REPAIR_ITEMS:
                cur_cfg = self.recipe["items"].setdefault(item.id, {"enabled": False})
                rec_defaults = item.defaults.get(prof, {})
                touched = self._touched_params.get(item.id, set())
                # 只更新用户尚未手动覆盖的非 enabled 参数推荐值，绝不重置已勾选的开关
                for k, v in rec_defaults.items():
                    if k == "enabled":
                        continue
                    if k not in touched:
                        cur_cfg[k] = copy.deepcopy(v)
            self._invalidate_cache(mark_dirty=self.has_any_enabled())
            self._ensure_built_locked()
            return self.get_state()

    def apply_recommended(self) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            prof = self.recipe.get("profile", "standard")
            items_cfg = self.recipe["items"]

            # 通用低/中风险推荐项（根据体检诊断结果决定是否启用）
            for item_id in SAFE_RECOMMENDED_IDS:
                fd = self.findings.get(item_id, {})
                if fd.get("need_fix", False):
                    if item_id == "gp.vkrn":
                        # 仅当不存在时推荐
                        items_cfg[item_id]["enabled"] = not fd.get("already_exists", False)
                    else:
                        items_cfg[item_id]["enabled"] = True

            if prof == "handwriting":
                fd_vpal = self.findings.get("gp.vpal", {})
                if fd_vpal.get("need_fix", False):
                    items_cfg["gp.vpal"]["enabled"] = True
                items_cfg["lg.dash"]["enabled"] = False
                items_cfg["lg.ellipsis"]["enabled"] = False
            else:
                items_cfg["gp.vpal"]["enabled"] = False
                for extra_lg in ("lg.dash", "lg.ellipsis"):
                    if self.findings.get(extra_lg, {}).get("need_fix", False):
                        items_cfg[extra_lg]["enabled"] = True

            self._invalidate_cache(mark_dirty=True)
            self._ensure_built_locked()
            return self.get_state()

    def reset_all_items(self) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("请先打开字体文件。")
            prof = self.recipe.get("profile", "standard")
            self.recipe = self._blank_recipe(prof, hint=self.file_name)
            self._touched_params = {}
            self._dirty_unsaved = False
            self._invalidate_cache(mark_dirty=False)
            self._ensure_built_locked()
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
                missing = [dep for dep in item.requires if not items_cfg.get(dep, {}).get("enabled", False)]
                if missing and not auto_enable_deps:
                    return {
                        "ok": False,
                        "needs_deps": True,
                        "item_id": item_id,
                        "missing_deps": missing,
                        "missing_titles": [REPAIR_ITEM_MAP[d].title for d in missing if d in REPAIR_ITEM_MAP],
                    }
                if missing and auto_enable_deps:
                    for dep in missing:
                        items_cfg.setdefault(dep, {})["enabled"] = True

            cur_cfg = items_cfg.setdefault(item_id, {"enabled": False})
            touched = self._touched_params.setdefault(item_id, set())
            for k, v in patch.items():
                cur_cfg[k] = copy.deepcopy(v)
                if k != "enabled":
                    touched.add(k)

            # 如果关闭了某项，级联关闭依赖它的开启项
            if patch.get("enabled") is False:
                for other in ALL_REPAIR_ITEMS:
                    if item_id in other.requires and items_cfg.get(other.id, {}).get("enabled", False):
                        items_cfg[other.id]["enabled"] = False

            self._invalidate_cache(mark_dirty=True)
            self._ensure_built_locked()
            return {"ok": True, "state": self.get_state()}

    def _make_context(self, font: TTFont) -> RepairContext:
        prof = self.recipe.get("profile", "standard")
        mode = "ink_center" if prof == "handwriting" else "hhea_mid"
        y_top, y_info = compute_vert_origin_y(font, baseline_mode=mode, style_info=self.style_info)
        tol = 80 if prof == "handwriting" else 20
        return RepairContext(
            profile=prof,
            vert_origin_y=y_top,
            vert_origin_info=y_info,
            ruler=self.ruler,
            tolerance_1000=tol,
        )

    def _build_internal_locked(self) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
        if not self.orig_bytes:
            raise ValueError("尚未打开字体文件。")

        cfg_map = self.recipe["items"]
        enabled_items = [it for it in ALL_REPAIR_ITEMS if cfg_map.get(it.id, {}).get("enabled", False)]

        if not enabled_items:
            font_ro = self._parse_readonly_font(self.orig_bytes)
            ctx = self._make_context(font_ro)
            verify_res = verify_repair_footprint(
                self.orig_bytes,
                self.orig_bytes,
                [],
                cfg_map,
                font_ro,
                ctx,
            )
            report = build_repair_report(self.orig_bytes, ALL_REPAIR_ITEMS, cfg_map, ctx, verify_res)
            return self.orig_bytes, verify_res, report

        font = self._parse_readonly_font(self.orig_bytes)
        ctx = self._make_context(font)

        # 如果启用了 vm.tsb 的显式 baseline_mode，先更新 ctx.vert_origin_y
        tsb_cfg = cfg_map.get("vm.tsb", {})
        if tsb_cfg.get("enabled"):
            tsb_mode = str(tsb_cfg.get("baseline_mode", "hhea_mid"))
            y_top, y_info = compute_vert_origin_y(font, baseline_mode=tsb_mode, style_info=self.style_info)
            ctx.vert_origin_y = y_top
            ctx.vert_origin_info = y_info

        # 第一阶段：字形与度量项（把 vm.recalc / nm.* 放到 OpenType 合并之后）
        post_ot_ids = {"vm.recalc", "nm.rename", "nm.drop_ja"}
        for item in enabled_items:
            if item.id in post_ot_ids:
                continue
            item.apply(font, cfg_map.get(item.id, {}), ctx)

        # 第二阶段：GSUB / GPOS 增量写回（严格 6 步有序 + 不删原规则）
        if any([ctx.vert_map, ctx.wave_liga_map, ctx.fallback_vert_map, ctx.slant_map, ctx.dlig_map]):
            apply_gsub_incremental(
                font,
                vert_map=ctx.vert_map or None,
                wave_liga_map=ctx.wave_liga_map or None,
                fallback_vert_map=ctx.fallback_vert_map or None,
                slant_map=ctx.slant_map or None,
                dlig_map=ctx.dlig_map or None,
            )
        if any([ctx.vpal_map, ctx.vhal_map, ctx.vkrn_pairs]):
            apply_gpos_incremental(
                font,
                vpal_map=ctx.vpal_map or None,
                vhal_map=ctx.vhal_map or None,
                vkrn_pairs=ctx.vkrn_pairs or None,
            )

        # 第三阶段：重算极值 / 命名导出
        for item in enabled_items:
            if item.id in post_ot_ids:
                item.apply(font, cfg_map.get(item.id, {}), ctx)

        # 保留修字台从未声明修改的原表原始二进制字节（如被只读反编译过的 cmap / OS/2 / name 等），
        # 避免 FontTools 重编译造成 2 字节对齐差异，真正做到“未修之表逐字节原封不动”
        from fontTools.ttLib.tables.DefaultTable import DefaultTable

        orig_ro = self._parse_readonly_font(self.orig_bytes)
        declared_tables: set[str] = set()
        for item in enabled_items:
            fp = item.footprint(orig_ro, cfg_map.get(item.id, {}), ctx)
            declared_tables |= fp.tables | fp.may_add_tables
        for tag in list(orig_ro.keys()):
            if tag in ("GlyphOrder", "head", "loca", "maxp", "post", "hhea", "vhea", "hmtx", "vmtx", "glyf", "CFF "):
                continue
            if tag not in declared_tables and tag in font:
                raw_tbl = DefaultTable(tag)
                raw_tbl.data = orig_ro.getTableData(tag)
                font.tables[tag] = raw_tbl

        out = io.BytesIO()
        font.save(out)
        new_bytes = out.getvalue()

        verify_res = verify_repair_footprint(
            self.orig_bytes,
            new_bytes,
            enabled_items,
            cfg_map,
            font,
            ctx,
        )
        report = build_repair_report(self.orig_bytes, ALL_REPAIR_ITEMS, cfg_map, ctx, verify_res)
        return new_bytes, verify_res, report

    def _ensure_built_locked(self) -> None:
        if self._cached_bytes is None or self._cached_report is None or self._cached_verify is None:
            b, v, r = self._build_internal_locked()
            self._cached_bytes = b
            self._cached_verify = v
            self._cached_report = r

    def build_repaired_bytes(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if force:
                self._cached_bytes = None
            self._ensure_built_locked()
            return {
                "passed": bool(self._cached_verify and self._cached_verify["passed"]),
                "report": self._cached_report,
                "byte_size": len(self._cached_bytes or b""),
            }

    def export_font_bytes(self) -> tuple[bytes, str, dict[str, Any]]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("尚未打开字体文件。")
            self._ensure_built_locked()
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
            self._dirty_unsaved = False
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
            in_items = data.get("items", {})
            if isinstance(in_items, dict):
                for item_id, cfg in in_items.items():
                    if item_id in base["items"] and isinstance(cfg, dict):
                        base["items"][item_id].update(copy.deepcopy(cfg))
            self.recipe = base
            self._invalidate_cache(mark_dirty=True)
            self._ensure_built_locked()
            return self.get_state()

    def preview_text(
        self,
        text: str,
        direction: str = "vertical",
        features: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self.orig_bytes:
                raise ValueError("尚未打开字体文件。")
            self._ensure_built_locked()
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
            orig_font = self._parse_readonly_font(self.orig_bytes)
            orig_order = set(orig_font.getGlyphOrder())
            rep_bytes = self._cached_bytes or self.orig_bytes
            rep_font = self._parse_readonly_font(rep_bytes)

            before_svg = _layout_preview_svg(orig_font, text, direction, feats, orig_order)
            after_svg = _layout_preview_svg(rep_font, text, direction, feats, orig_order)
            return {
                "text": text,
                "direction": direction,
                "features": feats,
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
                        "modifies_original_outlines": item.modifies_original_outlines,
                        "requires": list(item.requires),
                        "finding": self.findings.get(item.id, {}),
                        "config": cfg,
                        "defaults": item.defaults,
                    }
                )

            return {
                "loaded": loaded,
                "file_name": self.file_name,
                "orig_path": self.orig_path,
                "font_info": self.font_info,
                "style_info": self.style_info,
                "profile": self.recipe.get("profile", "standard"),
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
