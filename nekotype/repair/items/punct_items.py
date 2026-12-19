"""
标点修改项（5.3）：
- pu.h_pos:  横排标点位置校正（⚠️ 改动原轮廓，整数平移不重拟合，支持逐字开关）
- pu.v_wire: 接入字体已有竖排标点字形（排除中式偏右 FE13..FE16）
- pu.v_gen:  生成缺失竖排标点（刚体旋转行列式 +1，手写模式不缩放）
- pu.quote:  竖排弯引号替换为日式 〝 〟
- pu.kana:   小假名竖排向右上微偏
- pu.colon:  ：；竖排顺时针旋转 90°（日式规范默认关闭）
- pu.grid:   九宫格手动指定（覆盖自动平移，报告单列）
"""

from __future__ import annotations

from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.repair.ot_merge import read_single_subst_map
from nekotype.repair.ruler import SLOT_LABELS, SMALL_KANA, get_target_center
from nekotype.shared.glyph_ops import (
    get_glyph_bounds,
    get_path_bounds,
    glyph_to_path,
    rotate_path_rigid,
    translate_glyph_in_place,
    translate_path,
    unique_glyph_name,
    write_glyph_path,
)

VERT_NAME_SUFFIXES = (".vert", "_vert", ".vrt2")
EXCLUDE_CHINESE_FE = {0xFE13, 0xFE14, 0xFE15, 0xFE16}
UPRIGHT_CENTER_PUNCT = ("！", "？", "：", "；", "・")


def _needs_upright_vert_center(
    font: TTFont,
    ch: str,
    bg: str,
    orig_vert: dict[str, str],
    tol: float,
) -> tuple[bool, float]:
    """判断全角正立标点（！？：；・）在原字体中是否严重偏离中线，需生成居中竖排副本。"""
    if ch not in UPRIGHT_CENTER_PUNCT or bg in orig_vert:
        return False, 0.0
    upem = float(font["head"].unitsPerEm)
    aw = float(font["hmtx"].metrics.get(bg, (0, 0))[0])
    if aw < 0.85 * upem:
        return False, 0.0
    b = get_glyph_bounds(font, bg)
    if not b:
        return False, 0.0
    cx = (b[0] + b[2]) / 2.0
    dx = 0.5 * upem - cx
    return abs(dx) > tol, dx


def _find_existing_vert(
    font: TTFont,
    base_glyph: str,
    meta: dict[str, Any],
    orig_vert: dict[str, str],
) -> tuple[str | None, str]:
    cmap = font.getBestCmap() or {}
    v_action = meta.get("v_action", "keep")
    if v_action in ("keep", "quote_to_prime"):
        return None, "none"
    if base_glyph in orig_vert and get_glyph_bounds(font, orig_vert[base_glyph]):
        return orig_vert[base_glyph], "orig_vert"
    for cp in meta.get("fe_cps", []):
        if cp in EXCLUDE_CHINESE_FE:
            continue
        g = cmap.get(cp)
        if g and get_glyph_bounds(font, g):
            return g, "fe_form"
    order_set = set(font.getGlyphOrder())
    for suf in VERT_NAME_SUFFIXES:
        cand = f"{base_glyph}{suf}"
        if cand in order_set and get_glyph_bounds(font, cand):
            return cand, "named_vert"
    return None, "none"


def _compute_h_shift(
    font: TTFont,
    ruler: dict[str, Any],
    ch: str,
    tol_1000: int,
    slot_override: str | None = None,
) -> tuple[str, int, int] | None:
    cmap = font.getBestCmap() or {}
    gn = cmap.get(ord(ch))
    if not gn:
        return None
    b = get_glyph_bounds(font, gn)
    if not b:
        return None
    upem = float(font["head"].unitsPerEm)
    hhea = font["hhea"]
    em_mid = (float(hhea.ascent) + float(hhea.descent)) / 2.0
    em_bottom = em_mid - 0.5 * upem
    tol = tol_1000 * (upem / 1000.0)

    target = get_target_center(ruler, ch, mode="h", slot_override=slot_override)
    if target is None:
        return None
    tx = target[0] * upem
    ty = em_bottom + target[1] * upem
    cx = (b[0] + b[2]) / 2.0
    cy = (b[1] + b[3]) / 2.0
    dx = int(round(tx - cx))
    dy = int(round(ty - cy))
    if slot_override is None and (abs(dx) <= tol and abs(dy) <= tol):
        return None
    if dx == 0 and dy == 0:
        return None
    return (gn, dx, dy)


class PuHPosItem(RepairItem):
    id = "pu.h_pos"
    group = "标点"
    title = "横排标点位置校正"
    what = "按神龙标尺将偏离过大的横排标点直接整数平移回标准位置"
    why = "部分字体句号、逗号、括号居中或偏上，导致横排标点位置不符合中文/日式阅读习惯"
    risk = "高（改原字形）"
    modifies_original_outlines = True
    sample_text = "「你好，世界。」"
    defaults = {
        "standard": {"enabled": False, "tolerance": 20, "chars": {}},
        "handwriting": {"enabled": False, "tolerance": 80, "chars": {}},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        puncts = ruler.get("punctuation", {})
        tol = 20
        off_chars: list[str] = []
        details: dict[str, list[int]] = {}
        for ch in puncts:
            sh = _compute_h_shift(font, ruler, ch, tol)
            if sh:
                off_chars.append(ch)
                details[ch] = [sh[1], sh[2]]
        return Finding(
            need_fix=len(off_chars) > 0,
            already_exists=True,
            count=len(off_chars),
            summary=f"{len(off_chars)} 个横排标点偏离标尺位置超过 20u" if off_chars else "横排标点位置已符合标尺",
            affected_chars=off_chars,
            extra={"shifts": details},
        )

    def _active_shifts(
        self,
        font: TTFont,
        cfg: dict[str, Any],
        ctx: RepairContext,
        grid_h_overrides: dict[str, str],
    ) -> list[tuple[str, str, int, int]]:
        puncts = ctx.ruler.get("punctuation", {})
        tol = int(cfg.get("tolerance", ctx.tolerance_1000))
        chars_cfg: dict[str, bool] = cfg.get("chars", {}) or {}
        out: list[tuple[str, str, int, int]] = []
        for ch in puncts:
            # 默认若 chars 里未显式设为 False 则视为勾选
            if ch in chars_cfg and not chars_cfg[ch]:
                continue
            if ch in grid_h_overrides:
                # 交给 pu.grid 处理
                continue
            sh = _compute_h_shift(font, ctx.ruler, ch, tol)
            if sh:
                out.append((ch, sh[0], sh[1], sh[2]))
        return out

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        grid_h = ctx.item_notes.get("pu.grid.cfg_h", {})
        shifts = self._active_shifts(font, cfg, ctx, grid_h)
        gs = {gn for _ch, gn, _dx, _dy in shifts}
        tbl = "glyf" if "glyf" in font else "CFF "
        return Footprint(tables={tbl, "hmtx"}, modified_glyphs=gs, allowed_hmtx_glyphs=gs)

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        grid_h = ctx.item_notes.get("pu.grid.cfg_h", {})
        shifts = self._active_shifts(font, cfg, ctx, grid_h)
        moved: list[str] = []
        for ch, gn, dx, dy in shifts:
            rx, ry = translate_glyph_in_place(font, gn, dx, dy)
            if rx != 0 or ry != 0:
                moved.append(f"「{ch}」({rx:+d}, {ry:+d})")
        ctx.item_notes[self.id] = {"moved": moved, "overridden_by_grid": list(grid_h.keys())}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 原标点轮廓与原字体一致 ✓"
        note = ctx.item_notes.get(self.id, {})
        moved = note.get("moved", [])
        ov = note.get("overridden_by_grid", [])
        msg = f"glyf/hmtx：平移 {len(moved)} 个标点（{'、'.join(moved[:5])}{'…' if len(moved) > 5 else ''}）" if moved else "横排标点均在容差内，未移动 ✓"
        if ov:
            msg += f"（{''.join(ov)} 已由九宫格覆盖）"
        return msg


class PuVWireItem(RepairItem):
    id = "pu.v_wire"
    group = "标点"
    title = "接入已有竖排标点形"
    what = "把字体里已有却未挂进 GSUB vert/vrt2 的竖排标点字形接上（排除中式偏右 FE13..FE16）"
    why = "不少字体自带竖排括号或全角呈现形但 GSUB vert 漏接，导致竖排软件仍用横排方向"
    risk = "低"
    sample_text = "「你好」（世界）……"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        orig_vert = read_single_subst_map(font, "vert")
        cmap = font.getBestCmap() or {}
        need_wire: list[str] = []
        for ch, meta in ruler.get("punctuation", {}).items():
            bg = cmap.get(ord(ch))
            if not bg:
                continue
            vg, src = _find_existing_vert(font, bg, meta, orig_vert)
            if vg and src != "orig_vert" and bg not in orig_vert:
                need_wire.append(ch)
        return Finding(
            need_fix=len(need_wire) > 0,
            already_exists=len(orig_vert) > 0,
            count=len(need_wire),
            summary=f"发现 {len(need_wire)} 个已有竖排形尚未接入 vert" if need_wire else f"已有 vert 映射 {len(orig_vert)} 条",
            affected_chars=need_wire,
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB"})
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        orig_vert = read_single_subst_map(font, "vert")
        cmap = font.getBestCmap() or {}
        wired: list[str] = []
        for ch, meta in ctx.ruler.get("punctuation", {}).items():
            if cfg.get("only_chars") and ch not in cfg["only_chars"]:
                continue
            bg = cmap.get(ord(ch))
            if not bg:
                continue
            vg, src = _find_existing_vert(font, bg, meta, orig_vert)
            if vg and src != "orig_vert" and bg not in orig_vert:
                ctx.vert_map[bg] = vg
                wired.append(ch)
        ctx.item_notes[self.id] = {"wired": wired}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · GSUB vert 与原字体一致 ✓"
        wired = ctx.item_notes.get(self.id, {}).get("wired", [])
        return f"GSUB vert/vrt2：接入 {len(wired)} 个已有竖排形（{''.join(wired)}）" if wired else "无待接入的已有竖排形 ✓"


class PuVGenItem(RepairItem):
    id = "pu.v_gen"
    group = "标点"
    title = "生成缺失竖排标点形"
    what = "用横排标点刚体旋转 90° 或平移生成缺失的竖排字形并挂入 vert/vrt2"
    why = "缺少竖排括号、破折号、波浪号时竖排阅读方向与位置错乱；手写规则保持原笔触不缩放"
    risk = "低"
    sample_text = "「你好」（世界）——……！"
    defaults = {
        "standard": {"enabled": False, "chars": {}},
        "handwriting": {"enabled": False, "chars": {}},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        orig_vert = read_single_subst_map(font, "vert")
        cmap = font.getBestCmap() or {}
        upem = float(font["head"].unitsPerEm)
        tol = 80.0 * (upem / 1000.0)
        missing: list[str] = []
        offcenter: list[str] = []
        for ch, meta in ruler.get("punctuation", {}).items():
            v_action = meta.get("v_action", "keep")
            bg = cmap.get(ord(ch))
            if not bg or not get_glyph_bounds(font, bg):
                continue
            if v_action == "keep":
                need_c, _dx = _needs_upright_vert_center(font, ch, bg, orig_vert, tol)
                if need_c:
                    offcenter.append(ch)
                continue
            if v_action == "quote_to_prime":
                continue
            vg, _src = _find_existing_vert(font, bg, meta, orig_vert)
            if vg is None:
                missing.append(ch)
        all_chars = missing + offcenter
        parts = []
        if missing:
            parts.append(f"缺少 {len(missing)} 个竖排标点形")
        if offcenter:
            parts.append(f"{len(offcenter)} 个正立标点（{''.join(offcenter)}）偏离竖排中线")
        return Finding(
            need_fix=len(all_chars) > 0,
            already_exists=len(all_chars) == 0,
            count=len(all_chars),
            summary="；".join(parts) if parts else "常用标点均已有居中竖排字形",
            affected_chars=all_chars,
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx"}, allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "glyf" in font:
            fp.tables.add("glyf")
        else:
            fp.tables.add("CFF ")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        orig_vert = read_single_subst_map(font, "vert")
        cmap = font.getBestCmap() or {}
        chars_cfg: dict[str, bool] = cfg.get("chars", {}) or {}
        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        tol = ctx.tolerance_1000 * (upem / 1000.0)
        generated: list[str] = []

        for ch, meta in ctx.ruler.get("punctuation", {}).items():
            if cfg.get("only_chars") and ch not in cfg["only_chars"]:
                continue
            if ch in chars_cfg and not chars_cfg[ch]:
                continue
            v_action = meta.get("v_action", "keep")
            if v_action == "quote_to_prime":
                continue
            bg = cmap.get(ord(ch))
            if not bg or bg in ctx.vert_map:
                continue

            if v_action == "keep":
                need_c, dx = _needs_upright_vert_center(font, ch, bg, orig_vert, tol)
                if not need_c:
                    continue
                p = glyph_to_path(font, bg)
                if len(p) == 0:
                    continue
                p = translate_path(p, dx, 0.0)
                cp = ord(ch)
                new_gn = unique_glyph_name(font, f"nk_u{cp:04X}.vert")
                actual_gn = write_glyph_path(font, new_gn, p, donor_glyph_name=bg, advance_width=int(round(upem)))
                if "vmtx" in font:
                    pb_new = get_path_bounds(p)
                    tsb = int(round(ctx.vert_origin_y - pb_new[3])) if pb_new else 0
                    font["vmtx"].metrics[actual_gn] = (int(round(upem)), tsb)
                ctx.vert_map[bg] = actual_gn
                ctx.added_glyphs.append(actual_gn)
                ctx.added_glyph_meta.append({"glyph": actual_gn, "label": f"U+{cp:04X}「{ch}」", "purpose": "竖排中线居中"})
                generated.append(ch)
                continue

            vg, _ = _find_existing_vert(font, bg, meta, orig_vert)
            if vg is not None:
                continue
            p = glyph_to_path(font, bg)
            pb = get_path_bounds(p)
            if not pb:
                continue
            if v_action == "rotate90":
                cx = (pb[0] + pb[2]) / 2.0
                cy = (pb[1] + pb[3]) / 2.0
                p = rotate_path_rigid(p, -90.0, pivot=(cx, cy))
                pb = get_path_bounds(p)
                if not pb:
                    continue

            target = get_target_center(ctx.ruler, ch, mode="v")
            if target:
                tx = target[0] * upem
                ty = em_bottom + target[1] * upem
                cx = (pb[0] + pb[2]) / 2.0
                cy = (pb[1] + pb[3]) / 2.0
                p = translate_path(p, tx - cx, ty - cy)

            cp = ord(ch)
            new_gn = unique_glyph_name(font, f"nk_u{cp:04X}.vert")
            actual_gn = write_glyph_path(font, new_gn, p, donor_glyph_name=bg, advance_width=int(round(upem)))
            if "vmtx" in font:
                pb_new = get_path_bounds(p)
                tsb = int(round(ctx.vert_origin_y - pb_new[3])) if pb_new else 0
                font["vmtx"].metrics[actual_gn] = (int(round(upem)), tsb)
            ctx.vert_map[bg] = actual_gn
            ctx.added_glyphs.append(actual_gn)
            ctx.added_glyph_meta.append({"glyph": actual_gn, "label": f"U+{cp:04X}「{ch}」", "purpose": "缺失竖排标点"})
            generated.append(ch)
        ctx.item_notes[self.id] = {"generated": generated}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成竖排标点字形 ✓"
        gen = ctx.item_notes.get(self.id, {}).get("generated", [])
        return f"新增 {len(gen)} 个竖排标点并接入 vert/vrt2（{''.join(gen)}）" if gen else "无需新增竖排标点 ✓"


class PuQuoteItem(RepairItem):
    id = "pu.quote"
    group = "标点"
    title = "弯引号竖排为 〝 〟"
    what = "竖排时将 “ ” ‘ ’ 通过 vert 替换为日漫常用的 〝 〟（U+301D / U+301F）"
    why = "西式弯引号在竖排中方向生硬，日漫嵌字习惯替换为双撇引号 〝 〟"
    risk = "低"
    sample_text = "“真的吗？”‘是的。’"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        has_primes = (0x301D in cmap) and (0x301F in cmap or 0x301E in cmap)
        has_quotes = any(ord(c) in cmap for c in "“”‘’")
        return Finding(
            need_fix=has_primes and has_quotes,
            already_exists=has_primes,
            count=4 if (has_primes and has_quotes) else 0,
            summary="字体已包含 〝 〟 字形，可挂入 vert 替换" if has_primes else "字体缺少 〝 〟 字形",
        )

    def _quote_needs_vert_clone(self, font: TTFont, ruler: dict[str, Any], qch: str, src_cp: int, src_g: str, vert_origin_y: float) -> bool:
        upem = float(font["head"].unitsPerEm)
        em_bottom = vert_origin_y - upem
        b = get_glyph_bounds(font, src_g)
        tgt = get_target_center(ruler, qch, mode="v")
        if not b or not tgt:
            return False
        if qch in ("”", "’") and src_cp == 0x301E:
            return True
        cx = (b[0] + b[2]) / 2.0
        cy = (b[1] + b[3]) / 2.0
        tx = tgt[0] * upem
        ty = em_bottom + tgt[1] * upem
        return abs(cx - tx) > 0.12 * upem or abs(cy - ty) > 0.12 * upem

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        cmap = font.getBestCmap() or {}
        need_clone = False
        pairs = (
            ("“", (0x301D,)),
            ("”", (0x301F, 0x301E)),
        )
        for qch, targets in pairs:
            for tcp in targets:
                tg = cmap.get(tcp)
                if tg and get_glyph_bounds(font, tg):
                    if self._quote_needs_vert_clone(font, ctx.ruler, qch, tcp, tg, ctx.vert_origin_y):
                        need_clone = True
                    break
        fp = Footprint(tables={"GSUB"})
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if need_clone:
            fp.allow_new_glyphs = True
            fp.tables |= {"hmtx", "vmtx", "glyf" if "glyf" in font else "CFF "}
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        pairs = (
            ("“", (0x301D,)),
            ("‘", (0x301D,)),
            ("”", (0x301F, 0x301E)),
            ("’", (0x301F, 0x301E)),
        )
        wired: list[str] = []
        cloned_cache: dict[str, str] = {}
        for qch, targets in pairs:
            bg = cmap.get(ord(qch))
            if not bg:
                continue
            for tcp in targets:
                tg = cmap.get(tcp)
                if tg and get_glyph_bounds(font, tg):
                    role_key = "open" if qch in ("“", "‘") else "close"
                    if role_key in cloned_cache:
                        ctx.vert_map[bg] = cloned_cache[role_key]
                        wired.append(qch)
                        break
                    if self._quote_needs_vert_clone(font, ctx.ruler, qch, tcp, tg, ctx.vert_origin_y):
                        p = glyph_to_path(font, tg)
                        pb = get_path_bounds(p)
                        tgt = get_target_center(ctx.ruler, qch, mode="v")
                        if pb and tgt:
                            cx = (pb[0] + pb[2]) / 2.0
                            cy = (pb[1] + pb[3]) / 2.0
                            p = translate_path(p, tgt[0] * upem - cx, (em_bottom + tgt[1] * upem) - cy)
                        tag_cp = 0x301D if role_key == "open" else 0x301F
                        new_gn = unique_glyph_name(font, f"nk_u{tag_cp:04X}.vert")
                        actual = write_glyph_path(font, new_gn, p, donor_glyph_name=tg, advance_width=int(round(upem)))
                        if "vmtx" in font:
                            pb2 = get_path_bounds(p)
                            tsb = int(round(ctx.vert_origin_y - pb2[3])) if pb2 else 0
                            font["vmtx"].metrics[actual] = (int(round(upem)), tsb)
                        ctx.added_glyphs.append(actual)
                        ctx.added_glyph_meta.append({"glyph": actual, "label": f"U+{tag_cp:04X}「{qch}」", "purpose": "竖排双撇引号"})
                        cloned_cache[role_key] = actual
                        ctx.vert_map[bg] = actual
                    else:
                        ctx.vert_map[bg] = tg
                    wired.append(qch)
                    break
        ctx.item_notes[self.id] = {"wired": wired, "cloned": list(cloned_cache.values())}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 引号竖排映射与原字体一致 ✓"
        w = ctx.item_notes.get(self.id, {}).get("wired", [])
        return f"GSUB vert：已将 {''.join(w)} 映射至 〝 / 〟" if w else "缺少 〝 〟 原字形，未修改 ✓"


class PuKanaItem(RepairItem):
    id = "pu.kana"
    group = "标点"
    title = "小假名竖排右上偏移"
    what = "为 ぁぃぅぇぉっゃゅょゎ 等小假名生成向右上微偏的竖排形并接入 vert"
    why = "日文竖排中小促音/拗音假名需靠右上方对齐，避免与前字中心线脱节"
    risk = "低"
    sample_text = "ちょっと待って！"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        orig_vert = read_single_subst_map(font, "vert")
        cmap = font.getBestCmap() or {}
        missing = [ch for ch in SMALL_KANA if ord(ch) in cmap and cmap[ord(ch)] not in orig_vert]
        return Finding(
            need_fix=len(missing) > 0,
            already_exists=len(missing) == 0,
            count=len(missing),
            summary=f"{len(missing)} 个小假名缺少竖排偏移形" if missing else "小假名已有竖排映射",
            affected_chars=missing,
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx"}, allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "glyf" in font:
            fp.tables.add("glyf")
        else:
            fp.tables.add("CFF ")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        orig_vert = read_single_subst_map(font, "vert")
        cmap = font.getBestCmap() or {}
        upem = float(font["head"].unitsPerEm)
        avg = ctx.ruler.get("small_kana_avg_shift", {"dx": 0.11, "dy": 0.12})
        dx = float(avg.get("dx", 0.11)) * upem
        dy = float(avg.get("dy", 0.12)) * upem
        gen: list[str] = []

        for ch in SMALL_KANA:
            bg = cmap.get(ord(ch))
            if not bg or bg in orig_vert or bg in ctx.vert_map:
                continue
            p = glyph_to_path(font, bg)
            if len(p) == 0:
                continue
            shifted = translate_path(p, dx, dy)
            new_gn = unique_glyph_name(font, f"nk_u{ord(ch):04X}.vert")
            actual = write_glyph_path(font, new_gn, shifted, donor_glyph_name=bg)
            ctx.vert_map[bg] = actual
            ctx.added_glyphs.append(actual)
            ctx.added_glyph_meta.append({"glyph": actual, "label": f"U+{ord(ch):04X}「{ch}」", "purpose": "小假名竖排"})
            gen.append(ch)
        ctx.item_notes[self.id] = {"generated": gen}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 小假名未新增竖排形 ✓"
        gen = ctx.item_notes.get(self.id, {}).get("generated", [])
        return f"新增 {len(gen)} 个小假名竖排偏移形并接入 vert" if gen else "小假名已有竖排映射 ✓"


class PuColonItem(RepairItem):
    id = "pu.colon"
    group = "标点"
    title = "：；竖排旋转 90°"
    what = "竖排时把全角冒号「：」与分号「；」顺时针旋转 90° 居中"
    why = "日式竖排规范通常保持 ：； 正立居中（默认关闭），仅部分中式/特殊排版需要旋转"
    risk = "低"
    sample_text = "注意：时间；地点。"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        return Finding(False, True, 0, "日式规范默认保持 ：； 正立，按需开启")

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx"}, allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "glyf" in font:
            fp.tables.add("glyf")
        else:
            fp.tables.add("CFF ")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        upem = float(font["head"].unitsPerEm)
        em_mid = ctx.vert_origin_y - 0.5 * upem
        gen: list[str] = []
        for ch in ("：", "；"):
            bg = cmap.get(ord(ch))
            if not bg:
                continue
            p = glyph_to_path(font, bg)
            pb = get_path_bounds(p)
            if not pb:
                continue
            cx = (pb[0] + pb[2]) / 2.0
            cy = (pb[1] + pb[3]) / 2.0
            p = rotate_path_rigid(p, -90.0, pivot=(cx, cy))
            pb2 = get_path_bounds(p)
            if pb2:
                p = translate_path(p, 0.5 * upem - (pb2[0] + pb2[2]) / 2.0, em_mid - (pb2[1] + pb2[3]) / 2.0)
            new_gn = unique_glyph_name(font, f"nk_u{ord(ch):04X}.vert")
            actual = write_glyph_path(font, new_gn, p, donor_glyph_name=bg)
            ctx.vert_map[bg] = actual
            ctx.added_glyphs.append(actual)
            ctx.added_glyph_meta.append({"glyph": actual, "label": f"U+{ord(ch):04X}「{ch}」", "purpose": "：；竖排旋转"})
            gen.append(ch)
        ctx.item_notes[self.id] = {"generated": gen}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · ：； 保持正立 ✓"
        gen = ctx.item_notes.get(self.id, {}).get("generated", [])
        return f"新增旋转后的 {''.join(gen)} 竖排形并接入 vert"


class PuGridItem(RepairItem):
    id = "pu.grid"
    group = "标点"
    title = "九宫格手动指定"
    what = "手动为指定标点调整九宫格目标位置（覆盖自动标尺偏移）"
    why = "个别个性字体的标点需要手工微调到指定角落或正中"
    risk = "高（改原字形）"
    modifies_original_outlines = True
    sample_text = "「你好，世界。」"
    defaults = {
        "standard": {"enabled": False, "h_overrides": {}},
        "handwriting": {"enabled": False, "h_overrides": {}},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        return Finding(False, True, 0, "按需对单个标点指定九宫格位置")

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        h_ov: dict[str, str] = cfg.get("h_overrides", {}) or {}
        cmap = font.getBestCmap() or {}
        gs = {cmap[ord(ch)] for ch in h_ov if len(ch) == 1 and ord(ch) in cmap}
        tbl = "glyf" if "glyf" in font else "CFF "
        return Footprint(tables={tbl, "hmtx"}, modified_glyphs=gs, allowed_hmtx_glyphs=gs)

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        h_ov: dict[str, str] = cfg.get("h_overrides", {}) or {}
        ctx.item_notes["pu.grid.cfg_h"] = dict(h_ov)
        moved: list[str] = []
        for ch, slot in h_ov.items():
            if len(ch) != 1:
                continue
            sh = _compute_h_shift(font, ctx.ruler, ch, 0, slot_override=slot)
            if sh:
                rx, ry = translate_glyph_in_place(font, sh[0], sh[1], sh[2])
                moved.append(f"「{ch}」→{SLOT_LABELS.get(slot, slot)}({rx:+d},{ry:+d})")
        ctx.item_notes[self.id] = {"moved": moved}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 无九宫格覆盖 ✓"
        moved = ctx.item_notes.get(self.id, {}).get("moved", [])
        return f"九宫格覆盖：{', '.join(moved)}" if moved else "已开启，暂未指定九宫格位置 ✓"
