"""
连字与替代集修改项（5.4）：
- lg.exclaim:   ！？连字组合（支持 15 种组合、独立开关、横排 2-5 连并排）
- lg.wave:      连续波浪号无缝衔接（〜〜 和 ～～ -> 长波浪，占 1 全角格，含兜底竖排）
- lg.dash:      不断开长破折号（—— -> 2-em 长破折号，含竖排）
- lg.ellipsis:  均匀 6 点省略号（…… -> 均匀 6 点，含竖排）
- lg.slant:     斜叹号替换（salt + ss01 + aalt，刚体旋转非切变）
- lg.slant_lig: 斜叹号连字组合（依赖 lg.slant 与 lg.exclaim：2~5 连 + 9 组混排）
"""

from __future__ import annotations

import hashlib
import math
import random
from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.repair.ot_merge import read_ligature_map, read_single_subst_map
from nekotype.shared.glyph_ops import (
    compensate_stroke_x,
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

# 核心 11 组与扩展 4 组，共 15 组 ！／？ 连字组合
DEFAULT_EXCLAIM_COMBOS: list[str] = [
    "！！！！！",
    "！！！！",
    "！！！？",
    "？！！！",
    "！！！",
    "！！？",
    "？！！",
    "！！",
    "！？",
    "？！",
    "？？",
]

EXTRA_EXCLAIM_COMBOS: list[str] = [
    "！？！",
    "？？！",
    "！？？",
    "？？？",
]

ALL_EXCLAIM_COMBOS: list[str] = DEFAULT_EXCLAIM_COMBOS + EXTRA_EXCLAIM_COMBOS

# 斜叹号混排 9 组（斜 ！ + 正 ？ 混排，与 4 组全斜 2~5 连构成完整斜叹号连字）
SLANT_ALL_EX_COMBOS: list[str] = ["！！！！！", "！！！！", "！！！", "！！"]
SLANT_MIXED_COMBOS: list[str] = [
    "！！！？",
    "？！！！",
    "！！？",
    "？！！",
    "！？！",
    "？？！",
    "！？？",
    "！？",
    "？！",
]


def _make_rng(seed: int, combo: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}:{combo}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _glyph_table_set(font: TTFont) -> set[str]:
    return {"glyf", "loca"} if "glyf" in font else {"CFF "}


def _set_v_advance(font: TTFont, gname: str, v_adv: int, vert_origin_y: float) -> None:
    """更新新增字形的竖排步进，保持 tsb 自洽。"""
    if "vmtx" not in font:
        return
    measured = get_glyph_bounds(font, gname)
    _old_vah, old_tsb = font["vmtx"].metrics.get(gname, (v_adv, 0))
    tsb = int(round(vert_origin_y - measured[3])) if measured is not None else old_tsb
    font["vmtx"].metrics[gname] = (int(v_adv), tsb)


def _build_exclaim_combo_path(
    ex_path: pathops.Path,
    q_path: pathops.Path,
    combo: str,
    upem: float,
    em_bottom: float,
    compensate_stroke: bool,
    stroke_comp_factor: float,
    jitter: float,
    seed: int,
) -> tuple[pathops.Path, int]:
    """构建单个 ！？ 组合路径，返回 (merged_path, advance_width)。"""
    n = len(combo)
    eb = get_path_bounds(ex_path)
    qb = get_path_bounds(q_path) if len(q_path) > 0 else None
    if not eb:
        return pathops.Path(), int(round(upem))

    ex_w = max(eb[2] - eb[0], 0.08 * upem)
    q_w = max((qb[2] - qb[0]) if qb else ex_w * 2.2, 0.14 * upem)

    target_box_map = {2: 0.72 * upem, 3: 0.84 * upem, 4: 0.94 * upem, 5: 1.06 * upem}
    gap_map = {2: 0.048 * upem, 3: 0.036 * upem, 4: 0.028 * upem, 5: 0.022 * upem}
    max_total_w = target_box_map.get(n, 1.06 * upem)
    gap = gap_map.get(n, 0.022 * upem)

    raw_widths = [ex_w if ch == "！" else q_w for ch in combo]
    base_sx_cap = {2: 0.94, 3: 0.86, 4: 0.78, 5: 0.72}.get(n, 0.72)
    fit_sx = (max_total_w - gap * (n - 1)) / max(sum(raw_widths), 1.0)
    sx = min(base_sx_cap, max(0.34, fit_sx))

    ref_cy = (eb[1] + eb[3]) / 2.0
    if qb:
        ref_cy = (ref_cy + (qb[1] + qb[3]) / 2.0) / 2.0
    box_mid_y = em_bottom + 0.5 * upem
    if abs(ref_cy - box_mid_y) > 0.18 * upem:
        ref_cy = box_mid_y

    rng = _make_rng(seed, combo)
    parts: list[pathops.Path] = []
    part_widths: list[float] = []

    comp_dx = 0.0
    if compensate_stroke and sx < 0.92 and stroke_comp_factor > 0.01:
        comp_dx = min((1.0 - sx) * 0.042 * upem * stroke_comp_factor, 0.022 * upem)

    for ch in combo:
        base_p = ex_path if ch == "！" else (q_path if qb else ex_path)
        bb = get_path_bounds(base_p)
        if not bb:
            continue
        cx = (bb[0] + bb[2]) / 2.0
        cy = (bb[1] + bb[3]) / 2.0
        item_sx = sx * (0.94 if (ch == "？" and n >= 3) else 1.0)
        p = scale_path(base_p, item_sx, 1.0, pivot=(cx, cy))

        if comp_dx > 0.8:
            p = compensate_stroke_x(p, comp_dx)

        if jitter > 0.01:
            tilt = rng.uniform(-4.5, 4.5) * jitter
            dy_j = rng.uniform(-0.032, 0.032) * upem * jitter
            sc_j = 1.0 + rng.uniform(-0.04, 0.04) * jitter
            pb = get_path_bounds(p)
            if pb:
                pcx, pcy = (pb[0] + pb[2]) / 2.0, (pb[1] + pb[3]) / 2.0
                p = scale_path(p, sc_j, sc_j, pivot=(pcx, pcy))
                p = rotate_path_rigid(p, tilt, pivot=(pcx, pcy))
                p = translate_path(p, 0.0, dy_j)

        pb = get_path_bounds(p)
        if not pb:
            continue
        base_dy = ref_cy - cy
        p = translate_path(p, -pb[0], base_dy)
        parts.append(p)
        part_widths.append(pb[2] - pb[0])

    if not parts:
        return pathops.Path(), int(round(upem))

    total_w = sum(part_widths) + gap * (len(parts) - 1)
    adv_w = int(round(upem))
    if total_w > 0.96 * upem and n >= 4:
        adv_w = int(round(max(upem, min(1.22 * upem, total_w + 0.06 * upem))))

    start_x = (adv_w - total_w) / 2.0
    placed: list[pathops.Path] = []
    cursor = start_x
    for p, pw in zip(parts, part_widths):
        placed.append(translate_path(p, cursor, 0.0))
        cursor += pw + gap

    merged = union_paths(placed, simplify=(comp_dx > 0.8))
    return merged, adv_w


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


class LgExclaimItem(RepairItem):
    id = "lg.exclaim"
    group = "连字与替代集"
    title = "！？连字组合（dlig）"
    what = "生成 ！！/！？/！！！ 等最多 15 组连字字形，写入 GSUB dlig，在全角格内横排并列"
    why = "日漫与轻小说常用连字感叹号/问号（竖排或横排并列），缺失时普通字体只能逐个堆叠"
    risk = "低"
    defaults = {
        "standard": {
            "enabled": False,
            "combos": list(DEFAULT_EXCLAIM_COMBOS),
            "compensate_stroke": True,
            "stroke_comp_factor": 0.35,
            "jitter": 0.0,
            "jitter_seed": 2026,
        },
        "handwriting": {
            "enabled": False,
            "combos": list(DEFAULT_EXCLAIM_COMBOS),
            "compensate_stroke": False,
            "stroke_comp_factor": 0.0,
            "jitter": 0.18,
            "jitter_seed": 2026,
        },
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        q_g = cmap.get(ord("？"))
        dlig = read_ligature_map(font, "dlig")
        existing: list[str] = []
        if ex_g and q_g:
            for combo in ALL_EXCLAIM_COMBOS:
                seq = tuple(ex_g if ch == "！" else q_g for ch in combo)
                if seq in dlig:
                    existing.append(combo)
        if not ex_g:
            return Finding(False, False, 0, "字体缺少全角「！」，无法生成连字")
        missing = len(ALL_EXCLAIM_COMBOS) - len(existing)
        return Finding(
            need_fix=missing > 0,
            already_exists=len(existing) > 0,
            count=missing,
            summary=(
                f"已有 {len(existing)}/15 组连字（仅补充缺失项）"
                if existing and missing > 0
                else ("15 组 ！？ 连字均已存在" if missing == 0 else "尚未包含 ！？ dlig 连字")
            ),
            affected_chars=existing,
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "vmtx" not in font:
            fp.may_add_tables.update({"vmtx", "vhea"})
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        q_g = cmap.get(ord("？"))
        if not ex_g:
            ctx.item_notes[self.id] = {"generated": []}
            return
        ex_path = glyph_to_path(font, ex_g)
        q_path = glyph_to_path(font, q_g) if q_g else pathops.Path()
        if len(ex_path) == 0:
            ctx.item_notes[self.id] = {"generated": []}
            return

        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        combos = [c for c in (cfg.get("combos") or DEFAULT_EXCLAIM_COMBOS) if c in ALL_EXCLAIM_COMBOS]
        combos.sort(key=len, reverse=True)

        existing_dlig = read_ligature_map(font, "dlig")
        comp_stroke = bool(cfg.get("compensate_stroke", True))
        comp_factor = float(cfg.get("stroke_comp_factor", 0.35))
        jitter = float(cfg.get("jitter", 0.0))
        seed = int(cfg.get("jitter_seed", 2026))

        generated: list[str] = []
        skipped_existing: list[str] = []
        for idx, combo in enumerate(combos):
            seq = tuple(ex_g if ch == "！" else (q_g or ex_g) for ch in combo)
            if seq in existing_dlig or seq in ctx.dlig_map:
                skipped_existing.append(combo)
                continue
            merged, adv_w = _build_exclaim_combo_path(
                ex_path,
                q_path,
                combo,
                upem,
                em_bottom,
                comp_stroke,
                comp_factor,
                jitter,
                seed,
            )
            if len(merged) == 0:
                continue
            gn = unique_glyph_name(font, f"nk_lig_{len(combo)}_{idx}")
            actual = write_glyph_path(font, gn, merged, donor_glyph_name=ex_g, advance_width=adv_w)
            _set_v_advance(font, actual, int(round(upem)), ctx.vert_origin_y)
            ctx.added_glyphs.append(actual)
            ctx.dlig_map[seq] = actual
            # 若原字「！」或「？」有 vert 变体，也在 dlig 写入对应竖排入口
            v_ex = ctx.vert_map.get(ex_g)
            v_q = ctx.vert_map.get(q_g) if q_g else None
            if (v_ex and v_ex != ex_g) or (v_q and q_g and v_q != q_g):
                v_seq = tuple((v_ex or ex_g) if ch == "！" else ((v_q or q_g) or ex_g) for ch in combo)
                if v_seq not in ctx.dlig_map:
                    ctx.dlig_map[v_seq] = actual
            generated.append(combo)

        ctx.item_notes[self.id] = {
            "generated": generated,
            "skipped_existing": skipped_existing,
        }

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成 ！？ 连字 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        sk = note.get("skipped_existing", [])
        parts = [f"GSUB dlig：新增 {len(gen)} 组连字（{' '.join(gen[:6])}{'…' if len(gen) > 6 else ''}）"]
        if sk:
            parts.append(f"保留字体已有 {len(sk)} 组")
        return "；".join(parts)


class LgWaveItem(RepairItem):
    id = "lg.wave"
    group = "连字与替代集"
    title = "连续波浪号无缝衔接"
    what = "将 〜+〜 与 ～+～（含混用）合成为无缝 1-em 长波浪（liga+dlig），并挂接第 ③ 步兜底 vert 竖排"
    why = "原字体输入连续波浪号常出现断节，且未挂接兜底 vert 时横排连字在竖排模式会保持横放"
    risk = "低"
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
        base_path = glyph_to_path(font, primary_g)
        built = _build_long_wave_paths(base_path, upem, ctx.vert_origin_y)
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

        # 所有波浪双连组合（包含 U+301C 与 U+FF5E 混连）挂入第 ② 步 liga+dlig
        all_gs = [g for _cp, g in wave_chars]
        for g1 in all_gs:
            for g2 in all_gs:
                ctx.wave_liga_map[(g1, g2)] = h_actual
        # 第 ③ 步兜底 vert：将横排长波浪转为竖排长波浪（Lookup 索引 > 第 ② 步）
        ctx.fallback_vert_map[h_actual] = v_actual

        # 如果原字单字已有 vert 变体且在第 ① 步被先替换了，也补一条 (v1, v2) -> v_actual
        v_gs = [ctx.vert_map[g] for g in all_gs if g in ctx.vert_map]
        for vg1 in v_gs:
            for vg2 in v_gs:
                ctx.wave_liga_map[(vg1, vg2)] = v_actual

        ctx.item_notes[self.id] = {"generated": [h_actual, v_actual], "cps": [hex(cp) for cp, _ in wave_chars]}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成连续长波浪 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        if not gen:
            return "字体缺少可用的波浪号，未生成"
        return f"GSUB liga+dlig + 兜底 vert：已构建无缝长波浪横/竖变体（{', '.join(gen)}）"


class LgDashItem(RepairItem):
    id = "lg.dash"
    group = "连字与替代集"
    title = "不断开长破折号（——）"
    what = "将两个连续 —（U+2014）合成为不断开的 2-em 长破折号（含竖排长线），挂入 GSUB dlig"
    why = "许多字体两个破折号之间有白边断缝，合成 2-em 连字保留手写纹理又不断开"
    risk = "低"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        dg = cmap.get(0x2014)
        if not dg:
            return Finding(False, False, 0, "字体缺少 U+2014（—）")
        aw = font["hmtx"].metrics.get(dg, (0, 0))[0]
        b = get_glyph_bounds(font, dg)
        upem = float(font["head"].unitsPerEm)
        if aw <= 0 or not b or (b[2] - b[0]) < 0.2 * upem:
            return Finding(False, False, 0, "U+2014 轮廓过窄或步进异常，不建议合成")
        dlig = read_ligature_map(font, "dlig")
        has = (dg, dg) in dlig
        return Finding(
            need_fix=not has,
            already_exists=has,
            count=0 if has else 1,
            summary="已有 —— 长破折号连字" if has else "可合并 —— 为 2-em 不断开长破折号",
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
        dg = cmap.get(0x2014)
        if not dg:
            return
        aw = font["hmtx"].metrics.get(dg, (0, 0))[0]
        if aw <= 0:
            return
        upem = float(font["head"].unitsPerEm)
        built = _build_long_dash_paths(glyph_to_path(font, dg), upem, ctx.vert_origin_y)
        if not built:
            return
        h_dash, v_dash = built

        h_gn = unique_glyph_name(font, "nk_long_dash.h")
        v_gn = unique_glyph_name(font, "nk_long_dash.v")
        h_actual = write_glyph_path(font, h_gn, h_dash, donor_glyph_name=dg, advance_width=int(round(2.0 * upem)))
        _set_v_advance(font, h_actual, int(round(upem)), ctx.vert_origin_y)
        v_actual = write_glyph_path(font, v_gn, v_dash, donor_glyph_name=dg, advance_width=int(round(upem)))
        _set_v_advance(font, v_actual, int(round(2.0 * upem)), ctx.vert_origin_y)
        ctx.added_glyphs.extend([h_actual, v_actual])

        ctx.dlig_map[(dg, dg)] = h_actual
        dg_v = ctx.vert_map.get(dg)
        if dg_v and dg_v != dg:
            ctx.dlig_map[(dg_v, dg_v)] = v_actual
        ctx.fallback_vert_map[h_actual] = v_actual
        ctx.item_notes[self.id] = {"generated": [h_actual, v_actual]}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成不断开长破折号 ✓"
        gen = ctx.item_notes.get(self.id, {}).get("generated", [])
        return f"GSUB dlig：已构建 2-em 长破折号横/竖变体（{', '.join(gen)}）" if gen else "未生成长破折号"


class LgEllipsisItem(RepairItem):
    id = "lg.ellipsis"
    group = "连字与替代集"
    title = "均匀 6 点省略号（……）"
    what = "将两个连续 …（U+2026）重排为点距严格均匀的 6 点省略号（含竖排），挂入 GSUB dlig"
    why = "标准 3 点省略号左右留白不均，连续输入两个时中间间距与两端差异明显"
    risk = "低"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        eg = cmap.get(0x2026)
        if not eg or not get_glyph_bounds(font, eg):
            return Finding(False, False, 0, "字体缺少 U+2026（…）")
        dlig = read_ligature_map(font, "dlig")
        has = (eg, eg) in dlig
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

        ctx.dlig_map[(eg, eg)] = h_actual
        eg_v = ctx.vert_map.get(eg)
        if eg_v and eg_v != eg:
            ctx.dlig_map[(eg_v, eg_v)] = v_actual
        ctx.fallback_vert_map[h_actual] = v_actual
        ctx.item_notes[self.id] = {"generated": [h_actual, v_actual]}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成均匀 6 点省略号 ✓"
        gen = ctx.item_notes.get(self.id, {}).get("generated", [])
        return f"GSUB dlig：已构建均匀 6 点省略号横/竖变体（{', '.join(gen)}）" if gen else "未生成省略号"


class LgSlantItem(RepairItem):
    id = "lg.slant"
    group = "连字与替代集"
    title = "斜叹号替换（salt / ss01 / aalt）"
    what = "通过刚体旋转（非切变）生成倾斜约 12° 的「！」字形，同时挂入 salt、ss01、aalt"
    why = "漫画和现代排版常用微斜感叹号表达情绪张力；刚体旋转能完全保留手写笔画粗细"
    risk = "低"
    defaults = {
        "standard": {"enabled": False, "slant_deg": 12.0},
        "handwriting": {"enabled": False, "slant_deg": 12.0},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        if not ex_g:
            return Finding(False, False, 0, "字体缺少全角「！」")
        ss01 = read_single_subst_map(font, "ss01")
        salt = read_single_subst_map(font, "salt")
        has = ex_g in ss01 or ex_g in salt
        return Finding(
            need_fix=not has,
            already_exists=has,
            count=0 if has else 1,
            summary="字体已包含斜叹号替换规则" if has else "可新增斜叹号替代表情字形（salt+ss01+aalt）",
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
        ex_g = cmap.get(ord("！"))
        if not ex_g:
            return
        ex_p = glyph_to_path(font, ex_g)
        eb = get_path_bounds(ex_p)
        if not eb:
            return
        slant_deg = float(cfg.get("slant_deg", 12.0))
        pivot = ((eb[0] + eb[2]) / 2.0, (eb[1] + eb[3]) / 2.0)
        # 使用刚体旋转（负角度在 Y 向上坐标为顺时针，使顶部向右倾斜），严禁切变
        slanted = rotate_path_rigid(ex_p, -slant_deg, pivot=pivot)
        upem = float(font["head"].unitsPerEm)
        ex_alt_gn = unique_glyph_name(font, "nk_exclam.slant")
        actual = write_glyph_path(font, ex_alt_gn, slanted, donor_glyph_name=ex_g, advance_width=int(round(upem)))
        _set_v_advance(font, actual, int(round(upem)), ctx.vert_origin_y)

        ctx.added_glyphs.append(actual)
        ctx.slant_map[ex_g] = actual
        ex_v = ctx.vert_map.get(ex_g)
        if ex_v and ex_v != ex_g:
            ctx.slant_map[ex_v] = actual

        ctx.slant_exclaim_glyph = actual
        ctx.slant_exclaim_path = slanted
        ctx.item_notes[self.id] = {"glyph": actual, "slant_deg": slant_deg}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成斜叹号 ✓"
        note = ctx.item_notes.get(self.id, {})
        gn = note.get("glyph")
        deg = note.get("slant_deg", 12.0)
        return f"GSUB salt+ss01+aalt：已刚体旋转 {deg:g}° 生成斜叹号（{gn}）" if gn else "未生成斜叹号"


class LgSlantLigItem(RepairItem):
    id = "lg.slant_lig"
    group = "连字与替代集"
    title = "斜叹号连字组合（4 组全斜 + 9 组混排）"
    what = "生成 2~5 连斜叹号以及 9 组「斜 ！ + 正 ？」混排连字，挂载于第 ⑤ 步 dlig（索引高于斜叹号单字替换）"
    why = "开启 salt/ss01 后如果不提供斜叹号对应的连字，连打 ！ 会跳回正立连字或断开"
    risk = "低"
    requires = ("lg.slant", "lg.exclaim")
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        return Finding(
            need_fix=False,
            already_exists=False,
            count=13,
            summary="依赖斜叹号替换与 ！？ 连字，可生成 13 组斜叹号连字",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if not ctx.slant_exclaim_glyph or ctx.slant_exclaim_path is None:
            ctx.item_notes[self.id] = {"generated": [], "reason": "未先生成斜叹号"}
            return
        cmap = font.getBestCmap() or {}
        q_g = cmap.get(ord("？"))
        q_path = glyph_to_path(font, q_g) if q_g else pathops.Path()
        ex_slant_g = ctx.slant_exclaim_glyph
        ex_slant_p = ctx.slant_exclaim_path

        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        is_hw = ctx.profile == "handwriting"
        comp_stroke = not is_hw
        comp_factor = 0.35 if comp_stroke else 0.0
        jitter = 0.14 if is_hw else 0.0

        targets = SLANT_ALL_EX_COMBOS + SLANT_MIXED_COMBOS
        targets.sort(key=len, reverse=True)
        q_v = ctx.vert_map.get(q_g) if q_g else None

        generated: list[str] = []
        for idx, combo in enumerate(targets):
            if "？" in combo and not q_g:
                continue
            merged, adv_w = _build_exclaim_combo_path(
                ex_slant_p,
                q_path,
                combo,
                upem,
                em_bottom,
                comp_stroke,
                comp_factor,
                jitter,
                2026 + idx,
            )
            if len(merged) == 0:
                continue
            gn = unique_glyph_name(font, f"nk_slig_{len(combo)}_{idx}")
            actual = write_glyph_path(font, gn, merged, donor_glyph_name=ex_slant_g, advance_width=adv_w)
            _set_v_advance(font, actual, int(round(upem)), ctx.vert_origin_y)
            ctx.added_glyphs.append(actual)

            seq = tuple(ex_slant_g if ch == "！" else (q_g or ex_slant_g) for ch in combo)
            ctx.dlig_map[seq] = actual
            if q_v and q_g and q_v != q_g and "？" in combo:
                v_seq = tuple(ex_slant_g if ch == "！" else q_v for ch in combo)
                ctx.dlig_map[v_seq] = actual
            generated.append(combo)

        ctx.item_notes[self.id] = {"generated": generated}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成斜叹号连字 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        if not gen and note.get("reason"):
            return f"未生成（{note['reason']}）"
        return f"GSUB dlig：已构建 {len(gen)} 组斜叹号及混排连字"
