"""长波浪、不断开长破折号与均匀 6 点省略号修改项（O4 拆分）。"""

from __future__ import annotations

from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.repair.items.ligature_common import _glyph_table_set, _set_v_advance
from nekotype.repair.ot_merge import get_effective_vert_variants, read_ligature_map
from nekotype.shared.glyph_ops import (
    get_glyph_bounds,
    get_path_bounds,
    glyph_to_path,
    rotate_path_rigid,
    scale_path,
    translate_path,
    union_paths,
    unique_glyph_name,
    write_glyph_path,
)


def _build_long_wave_paths(
    wave_path: pathops.Path,
    upem: float,
    vert_origin_y: float,
) -> tuple[pathops.Path, pathops.Path] | None:
    b = get_path_bounds(wave_path)
    if not b:
        return None
    w = b[2] - b[0]
    h = b[3] - b[1]
    if w < 0.1 * upem or h < 0.01 * upem:
        return None
    em_bottom = vert_origin_y - upem
    mid_y = em_bottom + 0.5 * upem

    p0 = translate_path(wave_path, -b[0], mid_y - (b[1] + b[3]) / 2.0)
    overlap = 0.04 * w
    p1 = translate_path(p0, w - overlap, 0.0)
    joined = union_paths([p0, p1], simplify=True)
    jb = get_path_bounds(joined)
    if not jb or (jb[2] - jb[0]) <= 1.0:
        return None
    sx = upem / (jb[2] - jb[0])
    h_wave = translate_path(joined, -jb[0], 0.0)
    h_wave = scale_path(h_wave, sx, 1.0, pivot=(0.0, mid_y))
    hb = get_path_bounds(h_wave)
    if not hb:
        return None
    v_wave = rotate_path_rigid(h_wave, -90.0, pivot=((hb[0] + hb[2]) / 2.0, mid_y))
    vb = get_path_bounds(v_wave)
    if not vb:
        return None
    v_wave = translate_path(
        v_wave,
        0.5 * upem - (vb[0] + vb[2]) / 2.0,
        mid_y - (vb[1] + vb[3]) / 2.0,
    )
    return h_wave, v_wave


def _build_long_dash_paths(
    dash_path: pathops.Path,
    upem: float,
    vert_origin_y: float,
) -> tuple[pathops.Path, pathops.Path] | None:
    b = get_path_bounds(dash_path)
    if not b:
        return None
    w = b[2] - b[0]
    h = b[3] - b[1]
    if w < 0.2 * upem or h < 0.005 * upem:
        return None
    em_bottom = vert_origin_y - upem
    mid_y = em_bottom + 0.5 * upem

    p = translate_path(dash_path, -b[0], mid_y - (b[1] + b[3]) / 2.0)
    target_w = 2.0 * upem
    step = w * 0.72
    p2 = translate_path(p, step, 0.0)
    p3 = translate_path(p, step * 2.0, 0.0)
    joined = union_paths([p, p2, p3], simplify=True)
    jb = get_path_bounds(joined)
    if not jb or (jb[2] - jb[0]) <= 1.0:
        return None
    h_dash = scale_path(translate_path(joined, -jb[0], 0.0), target_w / (jb[2] - jb[0]), 1.0, pivot=(0.0, mid_y))

    v_dash = rotate_path_rigid(h_dash, -90.0, pivot=(upem, mid_y))
    vb = get_path_bounds(v_dash)
    if not vb:
        return None
    v_dash = translate_path(
        v_dash,
        0.5 * upem - (vb[0] + vb[2]) / 2.0,
        vert_origin_y - vb[3],
    )
    return h_dash, v_dash


def _build_six_dot_ellipsis_paths(
    ell_path: pathops.Path,
    upem: float,
    vert_origin_y: float,
) -> tuple[pathops.Path, pathops.Path] | None:
    b = get_path_bounds(ell_path)
    if not b:
        return None
    em_bottom = vert_origin_y - upem
    mid_y = em_bottom + 0.5 * upem

    dots: list[tuple[float, pathops.Path]] = []
    for c in ell_path.contours:
        cb = get_path_bounds(c)
        if not cb:
            continue
        if (cb[2] - cb[0]) > 0.015 * upem and (cb[3] - cb[1]) > 0.015 * upem:
            dots.append(((cb[0] + cb[2]) / 2.0, c))
    dots.sort(key=lambda t: t[0])

    h_parts: list[pathops.Path] = []
    v_parts: list[pathops.Path] = []
    step = (2.0 * upem) / 6.0

    if len(dots) == 3:
        for i in range(6):
            src_dot = dots[i % 3][1]
            db = get_path_bounds(src_dot)
            if not db:
                continue
            dcx, dcy = (db[0] + db[2]) / 2.0, (db[1] + db[3]) / 2.0
            h_parts.append(translate_path(src_dot, (i + 0.5) * step - dcx, mid_y - dcy))
            v_parts.append(translate_path(src_dot, 0.5 * upem - dcx, vert_origin_y - (i + 0.5) * step - dcy))
    else:
        p_norm = translate_path(ell_path, 0.5 * upem - (b[0] + b[2]) / 2.0, mid_y - (b[1] + b[3]) / 2.0)
        h_parts = [p_norm, translate_path(p_norm, upem, 0.0)]
        vp0 = rotate_path_rigid(p_norm, -90.0, pivot=(0.5 * upem, mid_y))
        v_parts = [vp0, translate_path(vp0, 0.0, -upem)]

    return union_paths(h_parts, simplify=False), union_paths(v_parts, simplify=False)


class LgWaveItem(RepairItem):
    id = "lg.wave"
    group = "连字与替代集"
    title = "连续波浪号无缝衔接"
    what = "将 〜+〜 与 ～+～（含混用）合成为无缝 1-em 长波浪（liga+dlig），并挂接第 ③ 步兜底 vert 竖排"
    why = "原字体输入连续波浪号常出现断节，且未挂接兜底 vert 时横排连字在竖排模式会保持横放"
    risk = "低"
    sample_text = "波浪线〜〜〜〜与～～"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        wave_gs = [cmap[cp] for cp in (0x301C, 0xFF5E) if cp in cmap and get_glyph_bounds(font, cmap[cp])]
        if not wave_gs:
            return Finding(False, False, 0, "字体缺少波浪号（U+301C / U+FF5E）")
        liga = read_ligature_map(font, "liga")
        has_pair = any((g, g) in liga for g in wave_gs)
        return Finding(
            need_fix=not has_pair,
            already_exists=has_pair,
            count=0 if has_pair else len(wave_gs),
            summary="已有连续波浪连字" if has_pair else f"检测到 {len(wave_gs)} 个波浪码位可做无缝衔接",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        wave_chars: list[tuple[int, str]] = []
        for cp in (0x301C, 0xFF5E):
            g = cmap.get(cp)
            if g and get_glyph_bounds(font, g):
                wave_chars.append((cp, g))
        if not wave_chars:
            ctx.item_notes[self.id] = {"generated": []}
            return

        upem = float(font["head"].unitsPerEm)
        primary_cp, primary_g = wave_chars[0]
        built = _build_long_wave_paths(glyph_to_path(font, primary_g), upem, ctx.vert_origin_y)
        if not built:
            ctx.item_notes[self.id] = {"generated": []}
            return
        h_wave, v_wave = built

        h_gn = unique_glyph_name(font, f"nk_u{primary_cp:04X}_wave.liga")
        v_gn = unique_glyph_name(font, f"nk_u{primary_cp:04X}_wave.vert")
        h_actual = write_glyph_path(font, h_gn, h_wave, donor_glyph_name=primary_g, advance_width=int(round(upem)))
        _set_v_advance(font, h_actual, int(round(upem)), ctx.vert_origin_y)
        v_actual = write_glyph_path(font, v_gn, v_wave, donor_glyph_name=primary_g, advance_width=int(round(upem)))
        _set_v_advance(font, v_actual, int(round(upem)), ctx.vert_origin_y)
        ctx.added_glyphs.extend([h_actual, v_actual])
        ctx.added_glyph_meta.extend([
            {"glyph": h_actual, "label": "〜〜(横)", "purpose": "无缝长波浪"},
            {"glyph": v_actual, "label": "〜〜(竖)", "purpose": "竖排长波浪"},
        ])

        all_gs = [g for _cp, g in wave_chars]
        for g1 in all_gs:
            for g2 in all_gs:
                ctx.wave_liga_map[(g1, g2)] = h_actual
        ctx.fallback_vert_map[h_actual] = v_actual

        eff_vert = get_effective_vert_variants(font, ctx.vert_map)
        v_gs: list[str] = []
        for g in all_gs:
            for vg in eff_vert.get(g, []):
                if vg not in v_gs:
                    v_gs.append(vg)
        for vg1 in v_gs:
            for vg2 in v_gs:
                ctx.wave_liga_map[(vg1, vg2)] = v_actual

        ctx.item_notes[self.id] = {"generated": [h_actual, v_actual], "cps": [hex(cp) for cp, _ in wave_chars]}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成连续长波浪 ✓"
        gen = ctx.item_notes.get(self.id, {}).get("generated", [])
        if not gen:
            return "字体缺少可用的波浪号，未生成"
        return f"GSUB liga+dlig + 兜底 vert：已构建无缝长波浪横/竖变体（{', '.join(gen)}）"


class LgDashItem(RepairItem):
    id = "lg.dash"
    group = "连字与替代集"
    title = "不断开长破折号（——）"
    what = "将两个连续 — / ― / ─ 合成为不断开的 2-em 长破折号（含竖排长线），默认同时挂入 liga+dlig"
    why = "许多字体两个破折号之间有白边断缝，合成 2-em 连字保留手写纹理又不断开，挂入 liga 后 PS 默认直接生效"
    risk = "低"
    sample_text = "声音——突然停住了。"
    defaults = {
        "standard": {"enabled": False, "also_liga": True},
        "handwriting": {"enabled": False, "also_liga": True},
    }

    def _find_dash_glyphs(self, font: TTFont) -> list[tuple[int, str]]:
        cmap = font.getBestCmap() or {}
        upem = float(font["head"].unitsPerEm)
        found: list[tuple[int, str]] = []
        seen_g: set[str] = set()
        for cp in (0x2014, 0x2015, 0x2500):
            dg = cmap.get(cp)
            if not dg or dg in seen_g:
                continue
            aw = font["hmtx"].metrics.get(dg, (0, 0))[0]
            b = get_glyph_bounds(font, dg)
            if aw > 0 and b and (b[2] - b[0]) >= 0.2 * upem:
                found.append((cp, dg))
                seen_g.add(dg)
        return found

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        dashes = self._find_dash_glyphs(font)
        if not dashes:
            return Finding(False, False, 0, "字体缺少可用的全角破折号（U+2014 / U+2015 / U+2500）")
        dlig = read_ligature_map(font, "dlig")
        liga = read_ligature_map(font, "liga")
        primary_g = dashes[0][1]
        has = (primary_g, primary_g) in dlig or (primary_g, primary_g) in liga
        return Finding(
            need_fix=not has,
            already_exists=has,
            count=0 if has else len(dashes),
            summary="已有 —— 长破折号连字" if has else f"可合并 {len(dashes)} 种破折号（——）为 2-em 不断开长线",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        dashes = self._find_dash_glyphs(font)
        if not dashes:
            return
        primary_cp, primary_g = dashes[0]
        upem = float(font["head"].unitsPerEm)
        built = _build_long_dash_paths(glyph_to_path(font, primary_g), upem, ctx.vert_origin_y)
        if not built:
            return
        h_dash, v_dash = built

        h_gn = unique_glyph_name(font, "nk_long_dash.h")
        v_gn = unique_glyph_name(font, "nk_long_dash.v")
        h_actual = write_glyph_path(font, h_gn, h_dash, donor_glyph_name=primary_g, advance_width=int(round(2.0 * upem)))
        _set_v_advance(font, h_actual, int(round(upem)), ctx.vert_origin_y)
        v_actual = write_glyph_path(font, v_gn, v_dash, donor_glyph_name=primary_g, advance_width=int(round(upem)))
        _set_v_advance(font, v_actual, int(round(2.0 * upem)), ctx.vert_origin_y)
        ctx.added_glyphs.extend([h_actual, v_actual])
        ctx.added_glyph_meta.extend([
            {"glyph": h_actual, "label": "——(横)", "purpose": "2-em 长破折号"},
            {"glyph": v_actual, "label": "——(竖)", "purpose": "竖排长破折号"},
        ])

        also_liga = bool(cfg.get("also_liga", True))
        target_map = ctx.dlig_also_liga_map if also_liga else ctx.dlig_map
        all_gs = [dg for _cp, dg in dashes]
        for g1 in all_gs:
            for g2 in all_gs:
                target_map[(g1, g2)] = h_actual

        eff_vert = get_effective_vert_variants(font, ctx.vert_map)
        v_gs: list[str] = []
        for dg in all_gs:
            for vg in eff_vert.get(dg, []):
                if vg not in v_gs:
                    v_gs.append(vg)
        for vg1 in v_gs:
            for vg2 in v_gs:
                target_map[(vg1, vg2)] = v_actual

        ctx.fallback_vert_map[h_actual] = v_actual
        ctx.item_notes[self.id] = {
            "generated": [h_actual, v_actual],
            "also_liga": also_liga,
            "cps": [hex(cp) for cp, _ in dashes],
        }

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成不断开长破折号 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        tags = "liga+dlig" if note.get("also_liga", True) else "dlig"
        return f"GSUB {tags}：已构建 2-em 长破折号横/竖变体（{', '.join(gen)}）" if gen else "未生成长破折号"


class LgEllipsisItem(RepairItem):
    id = "lg.ellipsis"
    group = "连字与替代集"
    title = "均匀 6 点省略号（……）"
    what = "将两个连续 …（U+2026）重排为点距严格均匀的 6 点省略号（含竖排），默认同时挂入 liga+dlig"
    why = "标准 3 点省略号左右留白不均，连续输入两个时中间间距与两端差异明显"
    risk = "低"
    sample_text = "停下……别再说了。"
    defaults = {
        "standard": {"enabled": False, "also_liga": True},
        "handwriting": {"enabled": False, "also_liga": True},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        eg = cmap.get(0x2026)
        if not eg or not get_glyph_bounds(font, eg):
            return Finding(False, False, 0, "字体缺少 U+2026（…）")
        dlig = read_ligature_map(font, "dlig")
        liga = read_ligature_map(font, "liga")
        has = (eg, eg) in dlig or (eg, eg) in liga
        return Finding(
            need_fix=not has,
            already_exists=has,
            count=0 if has else 1,
            summary="已有 …… 6 点省略号连字" if has else "可重构 …… 为点距均匀的 6 点省略号",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        eg = cmap.get(0x2026)
        if not eg:
            return
        upem = float(font["head"].unitsPerEm)
        built = _build_six_dot_ellipsis_paths(glyph_to_path(font, eg), upem, ctx.vert_origin_y)
        if not built:
            return
        h_ell, v_ell = built

        h_gn = unique_glyph_name(font, "nk_ellipsis6.h")
        v_gn = unique_glyph_name(font, "nk_ellipsis6.v")
        h_actual = write_glyph_path(font, h_gn, h_ell, donor_glyph_name=eg, advance_width=int(round(2.0 * upem)))
        _set_v_advance(font, h_actual, int(round(upem)), ctx.vert_origin_y)
        v_actual = write_glyph_path(font, v_gn, v_ell, donor_glyph_name=eg, advance_width=int(round(upem)))
        _set_v_advance(font, v_actual, int(round(2.0 * upem)), ctx.vert_origin_y)
        ctx.added_glyphs.extend([h_actual, v_actual])
        ctx.added_glyph_meta.extend([
            {"glyph": h_actual, "label": "……(横)", "purpose": "均匀 6 点省略号"},
            {"glyph": v_actual, "label": "……(竖)", "purpose": "竖排 6 点省略号"},
        ])

        also_liga = bool(cfg.get("also_liga", True))
        target_map = ctx.dlig_also_liga_map if also_liga else ctx.dlig_map
        target_map[(eg, eg)] = h_actual
        eff_vert = get_effective_vert_variants(font, ctx.vert_map)
        for eg_v in eff_vert.get(eg, []):
            target_map[(eg_v, eg_v)] = v_actual
        ctx.fallback_vert_map[h_actual] = v_actual
        ctx.item_notes[self.id] = {"generated": [h_actual, v_actual], "also_liga": also_liga}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成均匀 6 点省略号 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        tags = "liga+dlig" if note.get("also_liga", True) else "dlig"
        return f"GSUB {tags}：已构建均匀 6 点省略号横/竖变体（{', '.join(gen)}）" if gen else "未生成省略号"
