"""
模块 3：自由连字 dlig 与替代集 ss01（ligatures）
- 感叹号 / 问号组合（2~5 连，竖排单格内横向并排，4~5 连允许略微出格）
- 标准字体：横向压缩 + 笔画粗细补偿；手写字体：仅压缩 + 可选轻微随机倾斜/高低（确定性种子）
- 可选 ss01 斜感叹号替代集（同时挂接含 ss01 感叹号的连字组合）
- 连续连字：〜〜/～～ -> 无缝长波浪、—— -> 不断开长破折号、…… -> 均匀 6 点省略号
"""

from __future__ import annotations

import hashlib
import math
import random
from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype.core.glyph_ops import (
    compensate_stroke_x,
    get_glyph_bounds,
    get_path_bounds,
    glyph_to_path,
    glyph_to_svg_d,
    rotate_path_deg,
    scale_path,
    shear_path_x,
    translate_path,
    union_paths,
    unique_glyph_name,
    write_glyph_path,
)
from nekotype.core.ot_builder import read_ligature_map, read_single_subst_map
from nekotype.core.recipe import ALL_EXCLAIM_COMBOS


def _make_rng(seed: int, combo: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}:{combo}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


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
    """
    构建单个 ！？ 组合字形路径，返回 (merged_path, advance_width)。
    目标效果与神龙明宋一致：
      - 2~3 连：紧致居中于 1000 全角格内
      - 4 连：尽量贴满 1000（如问号较多则允许到 1040）
      - 5 连：允许略微出格（参考神龙 5 连宽 1000~1180）
    """
    n = len(combo)
    eb = get_path_bounds(ex_path)
    qb = get_path_bounds(q_path) if len(q_path) > 0 else None
    if not eb:
        return pathops.Path(), int(round(upem))

    ex_w = max(eb[2] - eb[0], 0.08 * upem)
    ex_h = max(eb[3] - eb[1], 0.20 * upem)
    q_w = max((qb[2] - qb[0]) if qb else ex_w * 2.2, 0.14 * upem)
    q_h = max((qb[3] - qb[1]) if qb else ex_h, 0.20 * upem)

    # 目标总宽与单字横向压缩系数（按组合长度与字符数自适应）
    target_box_map = {
        2: 0.72 * upem,
        3: 0.84 * upem,
        4: 0.94 * upem,
        5: 1.06 * upem,
    }
    gap_map = {
        2: 0.048 * upem,
        3: 0.036 * upem,
        4: 0.028 * upem,
        5: 0.022 * upem,
    }
    max_total_w = target_box_map.get(n, 1.06 * upem)
    gap = gap_map.get(n, 0.022 * upem)

    # 基础自然宽度（若 ！？ 较胖，则统一压缩）
    raw_widths = [ex_w if ch == "！" else q_w for ch in combo]
    raw_sum = sum(raw_widths) + gap * (n - 1)

    # 即使 ！！ 本身很窄，也按长度做轻微视觉压缩（与日漫感叹号节奏一致）
    base_sx_cap = {2: 0.94, 3: 0.86, 4: 0.78, 5: 0.72}.get(n, 0.72)
    fit_sx = (max_total_w - gap * (n - 1)) / max(sum(raw_widths), 1.0)
    sx = min(base_sx_cap, max(0.34, fit_sx))

    # 统一基准纵中心（保持 ！ ？ 高度协调对齐）
    ref_cy = (eb[1] + eb[3]) / 2.0
    if qb:
        ref_cy = (ref_cy + (qb[1] + qb[3]) / 2.0) / 2.0
    # 防止原字偏离格子中心太远
    box_mid_y = em_bottom + 0.5 * upem
    if abs(ref_cy - box_mid_y) > 0.18 * upem:
        ref_cy = box_mid_y

    rng = _make_rng(seed, combo)
    parts: list[pathops.Path] = []
    part_widths: list[float] = []

    # 竖排中 ！ ？ 的笔画补偿量（压缩越多补得越多，但严格限幅）
    comp_dx = 0.0
    if compensate_stroke and sx < 0.92 and stroke_comp_factor > 0.01:
        comp_dx = (1.0 - sx) * 0.042 * upem * stroke_comp_factor
        comp_dx = min(comp_dx, 0.022 * upem)

    for ch in combo:
        base_p = ex_path if ch == "！" else (q_path if qb else ex_path)
        bb = get_path_bounds(base_p)
        if not bb:
            continue
        cx = (bb[0] + bb[2]) / 2.0
        cy = (bb[1] + bb[3]) / 2.0
        # 问号略胖时额外微压一点点，避免抢戏
        item_sx = sx * (0.94 if (ch == "？" and n >= 3) else 1.0)
        sy = 1.0
        p = scale_path(base_p, item_sx, sy, pivot=(cx, cy))

        if comp_dx > 0.8:
            p = compensate_stroke_x(p, comp_dx)

        # 手写模式轻微随机倾斜、高低错位与极小缩放
        if jitter > 0.01:
            tilt = rng.uniform(-4.5, 4.5) * jitter
            dy_j = rng.uniform(-0.032, 0.032) * upem * jitter
            sc_j = 1.0 + rng.uniform(-0.04, 0.04) * jitter
            pb = get_path_bounds(p)
            if pb:
                pcx, pcy = (pb[0] + pb[2]) / 2.0, (pb[1] + pb[3]) / 2.0
                p = scale_path(p, sc_j, sc_j, pivot=(pcx, pcy))
                p = rotate_path_deg(p, tilt, pivot=(pcx, pcy))
                p = translate_path(p, 0.0, dy_j)

        pb = get_path_bounds(p)
        if not pb:
            continue
        # 归一化到左边缘 x=0，垂直对齐到 ref_cy
        cur_dy = ref_cy - (pb[1] + pb[3]) / 2.0 if ch == "！" else (ref_cy - (pb[1] + pb[3]) / 2.0)
        # 保留手写 jitter 引入的微弱 dy（上面已经加上，这里按原始 cy 差值对齐）
        base_dy = ref_cy - cy
        p = translate_path(p, -pb[0], base_dy)
        parts.append(p)
        part_widths.append(pb[2] - pb[0])

    if not parts:
        return pathops.Path(), int(round(upem))

    total_w = sum(part_widths) + gap * (len(parts) - 1)
    # 超过 1.02 em 时适当放大横排 advanceWidth（竖排仍为 1 em，4~5 连允许略出格）
    adv_w = int(round(upem))
    if total_w > 0.96 * upem and n >= 4:
        adv_w = int(round(max(upem, min(1.22 * upem, total_w + 0.06 * upem))))

    start_x = (adv_w - total_w) / 2.0
    placed: list[pathops.Path] = []
    cursor = start_x
    for p, pw in zip(parts, part_widths):
        placed.append(translate_path(p, cursor, 0.0))
        cursor += pw + gap

    # 若各字符互不重叠，不强制 simplify 以完整保留原二次曲线手感；若存在交叠再 union
    merged = union_paths(placed, simplify=(comp_dx > 0.8))
    return merged, adv_w


def _build_long_wave_paths(
    wave_path: pathops.Path,
    upem: float,
    vert_origin_y: float,
) -> tuple[pathops.Path, pathops.Path] | None:
    """
    将单个波浪号 〜/～ 拼成无缝衔接的长波浪（占 1 个全角格，参考神龙 〰 / ⌇）：
    两个波浪首尾微叠并 union，拉齐到 0..upem，这样连续输入 〜〜〜〜 也不会断开！
    """
    b = get_path_bounds(wave_path)
    if not b:
        return None
    w = b[2] - b[0]
    h = b[3] - b[1]
    if w < 0.1 * upem or h < 0.01 * upem:
        return None
    em_bottom = vert_origin_y - upem
    mid_y = em_bottom + 0.5 * upem

    # 单个波浪移到 x=0..w, 居中 mid_y
    p0 = translate_path(wave_path, -b[0], mid_y - (b[1] + b[3]) / 2.0)
    # 略微重叠 4% 保证布尔并集不断裂
    overlap = 0.04 * w
    p1 = translate_path(p0, w - overlap, 0.0)
    joined = union_paths([p0, p1], simplify=True)
    jb = get_path_bounds(joined)
    if not jb or (jb[2] - jb[0]) <= 1.0:
        return None
    # 横向铺满 0..upem（若连续 〜〜〜〜 就能无缝拼接）
    sx = upem / (jb[2] - jb[0])
    h_wave = translate_path(joined, -jb[0], 0.0)
    h_wave = scale_path(h_wave, sx, 1.0, pivot=(0.0, mid_y))
    # 竖排长波浪：顺时针旋转 90°，垂直铺满 em_bottom..vert_origin_y，水平居中
    hb = get_path_bounds(h_wave)
    if not hb:
        return None
    v_wave = rotate_path_deg(h_wave, -90.0, pivot=((hb[0] + hb[2]) / 2.0, mid_y))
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
    """
    构建不断开的 2-em 长破折号（——），保留原字形笔画粗细与手写起伏，消除中间断缝。
    """
    b = get_path_bounds(dash_path)
    if not b:
        return None
    w = b[2] - b[0]
    h = b[3] - b[1]
    if w < 0.2 * upem or h < 0.005 * upem:
        return None
    em_bottom = vert_origin_y - upem
    mid_y = em_bottom + 0.5 * upem

    # 将原破折号横向拉满 0..2*upem（若两端留白较大，拉满后与相邻 —— 也能无缝连接）
    p = translate_path(dash_path, -b[0], mid_y - (b[1] + b[3]) / 2.0)
    target_w = 2.0 * upem
    # 拼接三段重叠后缩放，保留手写纹理感而非生硬拉伸两端圆头
    step = w * 0.72
    p2 = translate_path(p, step, 0.0)
    p3 = translate_path(p, step * 2.0, 0.0)
    joined = union_paths([p, p2, p3], simplify=True)
    jb = get_path_bounds(joined)
    if not jb or (jb[2] - jb[0]) <= 1.0:
        return None
    h_dash = scale_path(translate_path(joined, -jb[0], 0.0), target_w / (jb[2] - jb[0]), 1.0, pivot=(0.0, mid_y))

    # 竖排 2-em 长线：垂直占据 (vert_origin_y - 2*upem) .. vert_origin_y，水平居中
    v_dash = rotate_path_deg(h_dash, -90.0, pivot=(upem, mid_y))
    vb = get_path_bounds(v_dash)
    if not vb:
        return None
    target_v_top = vert_origin_y
    v_dash = translate_path(
        v_dash,
        0.5 * upem - (vb[0] + vb[2]) / 2.0,
        target_v_top - vb[3],
    )
    return h_dash, v_dash


def _build_six_dot_ellipsis_paths(
    ell_path: pathops.Path,
    upem: float,
    vert_origin_y: float,
) -> tuple[pathops.Path, pathops.Path] | None:
    """
    构建点距严格均匀的 6 点省略号（……，横排/竖排均占 2*upem）。
    提取原省略号中的 3 个独立点（若识别到 3 个主轮廓），按等距重排为 6 个点；
    若原字形结构特殊，则退化为两份等距排列。
    """
    b = get_path_bounds(ell_path)
    if not b:
        return None
    em_bottom = vert_origin_y - upem
    mid_y = em_bottom + 0.5 * upem
    contours = list(ell_path.contours)

    # 过滤极小噪点，按 x 排序
    dots: list[tuple[float, pathops.Path]] = []
    for c in contours:
        cb = get_path_bounds(c)
        if not cb:
            continue
        if (cb[2] - cb[0]) > 0.015 * upem and (cb[3] - cb[1]) > 0.015 * upem:
            dots.append(((cb[0] + cb[2]) / 2.0, c))
    dots.sort(key=lambda t: t[0])

    h_parts: list[pathops.Path] = []
    v_parts: list[pathops.Path] = []
    total_span = 2.0 * upem
    step = total_span / 6.0

    if len(dots) == 3:
        # 使用原 3 点循环排布成 6 点（保留手写点形微差），严格等距
        for i in range(6):
            src_dot = dots[i % 3][1]
            db = get_path_bounds(src_dot)
            if not db:
                continue
            dcx, dcy = (db[0] + db[2]) / 2.0, (db[1] + db[3]) / 2.0
            tx = (i + 0.5) * step
            h_parts.append(translate_path(src_dot, tx - dcx, mid_y - dcy))
            ty = vert_origin_y - (i + 0.5) * step
            v_parts.append(translate_path(src_dot, 0.5 * upem - dcx, ty - dcy))
    else:
        # 兜底：两份原字形分别居中于 [0, upem] 和 [upem, 2*upem]
        p_norm = translate_path(ell_path, 0.5 * upem - (b[0] + b[2]) / 2.0, mid_y - (b[1] + b[3]) / 2.0)
        h_parts = [p_norm, translate_path(p_norm, upem, 0.0)]
        vp0 = rotate_path_deg(p_norm, -90.0, pivot=(0.5 * upem, mid_y))
        v_parts = [vp0, translate_path(vp0, 0.0, -upem)]

    h_path = union_paths(h_parts, simplify=False)
    v_path = union_paths(v_parts, simplify=False)
    return h_path, v_path


def apply_ligatures(
    font: TTFont,
    cfg: dict[str, Any],
    vert_map: dict[str, str],
    vert_origin_y: float,
) -> tuple[
    dict[str, str] | None,
    dict[tuple[str, ...], str] | None,
    dict[tuple[str, ...], str],
    dict[str, Any],
]:
    """
    构建连字字形并返回：
      (ss01_map, dlig_map, dlig_post_vert_map, summary)
    同时会将长波浪/长破折号/6点省略号的竖排变体写入传入的 vert_map，
    而 ！？ 组合字形明确不加入 vert_map（因为本身即竖排单格横向并排）。
    """
    orig_ss01 = read_single_subst_map(font, "ss01")
    orig_dlig = read_ligature_map(font, "dlig")

    if not cfg.get("enabled", True):
        return (orig_ss01 or None), (orig_dlig or None), {}, {"applied": False, "generated": []}

    upem = float(font["head"].unitsPerEm)
    em_bottom = vert_origin_y - upem
    cmap = font.getBestCmap() or {}

    ss01_map = dict(orig_ss01)
    dlig_map = dict(orig_dlig)
    dlig_post_vert: dict[tuple[str, ...], str] = {}
    generated_info: list[dict[str, Any]] = []

    ex_g = cmap.get(ord("！"))
    q_g = cmap.get(ord("？"))
    ex_alt_g: str | None = None

    # 1. 可选 ss01 斜感叹号
    if cfg.get("ss01_slanted_exclaim", False) and ex_g:
        ex_p = glyph_to_path(font, ex_g)
        eb = get_path_bounds(ex_p)
        if eb:
            slant_deg = float(cfg.get("ss01_slant_deg", 11.0))
            pivot = ((eb[0] + eb[2]) / 2.0, (eb[1] + eb[3]) / 2.0)
            slanted = shear_path_x(ex_p, slant_deg, pivot=pivot)
            ex_alt_g = unique_glyph_name(font, "nk_exclam.ss01")
            write_glyph_path(
                font,
                ex_alt_g,
                slanted,
                advance_width=int(round(upem)),
                vert_advance=int(round(upem)),
                vert_origin_y=vert_origin_y,
            )
            ss01_map[ex_g] = ex_alt_g
            generated_info.append({"input": "！（ss01 斜）", "glyph": ex_alt_g, "kind": "ss01"})

    # 2. 感叹号 / 问号组合（最长优先）
    combos = [c for c in cfg.get("combos", []) if c in ALL_EXCLAIM_COMBOS]
    combos.sort(key=lambda s: (-len(s), ALL_EXCLAIM_COMBOS.index(s)))

    if cfg.get("exclaim_enabled", True) and combos and (ex_g or q_g):
        ex_path = glyph_to_path(font, ex_g) if ex_g else pathops.Path()
        q_path = glyph_to_path(font, q_g) if q_g else pathops.Path()
        comp_stroke = bool(cfg.get("compensate_stroke", False))
        comp_factor = float(cfg.get("stroke_comp_factor", 0.35))
        jitter = float(cfg.get("handwriting_jitter", 0.0))
        seed = int(cfg.get("jitter_seed", 2026))

        for combo in combos:
            if "！" in combo and not ex_g:
                continue
            if "？" in combo and not q_g:
                continue
            seq = tuple(ex_g if ch == "！" else q_g for ch in combo)
            tag = "".join("E" if ch == "！" else "Q" for ch in combo)
            merged_p, adv_w = _build_exclaim_combo_path(
                ex_path=ex_path,
                q_path=q_path,
                combo=combo,
                upem=upem,
                em_bottom=em_bottom,
                compensate_stroke=comp_stroke,
                stroke_comp_factor=comp_factor,
                jitter=jitter,
                seed=seed,
            )
            if len(merged_p) == 0:
                continue
            dst = unique_glyph_name(font, f"nk_dlig_{tag}")
            write_glyph_path(
                font,
                dst,
                merged_p,
                advance_width=adv_w,
                vert_advance=int(round(upem)),
                vert_origin_y=vert_origin_y,
            )
            dlig_map[seq] = dst
            # 明确不放进 vert_map
            vert_map.pop(dst, None)
            generated_info.append({"input": combo, "glyph": dst, "kind": "exclaim", "adv_w": adv_w})

            # 若开启 ss01 斜感叹号，也为替换后的斜感叹号序列生成对应连字
            if ex_alt_g and "！" in combo:
                alt_ex_path = glyph_to_path(font, ex_alt_g)
                alt_seq = tuple(ex_alt_g if ch == "！" else q_g for ch in combo)
                if "？" not in combo:
                    alt_p, alt_aw = _build_exclaim_combo_path(
                        ex_path=alt_ex_path,
                        q_path=q_path,
                        combo=combo,
                        upem=upem,
                        em_bottom=em_bottom,
                        compensate_stroke=comp_stroke,
                        stroke_comp_factor=comp_factor,
                        jitter=jitter,
                        seed=seed + 17,
                    )
                    alt_dst = unique_glyph_name(font, f"nk_dlig_{tag}.ss01")
                    write_glyph_path(
                        font,
                        alt_dst,
                        alt_p,
                        advance_width=alt_aw,
                        vert_advance=int(round(upem)),
                        vert_origin_y=vert_origin_y,
                    )
                    dlig_map[alt_seq] = alt_dst
                else:
                    dlig_map[alt_seq] = dst

    # 3. 长波浪 〜〜 / ～～ -> 无缝长波浪
    if cfg.get("long_wave", True):
        wave_glyphs: list[str] = []
        for cp in (0x301C, 0xFF5E):  # 〜 和 ～
            wg = cmap.get(cp)
            if wg and wg not in wave_glyphs and get_glyph_bounds(font, wg):
                wave_glyphs.append(wg)
        if wave_glyphs:
            res = _build_long_wave_paths(glyph_to_path(font, wave_glyphs[0]), upem, vert_origin_y)
            if res:
                hw, vw = res
                hg = unique_glyph_name(font, "nk_longwave")
                vg = unique_glyph_name(font, "nk_longwave.vert")
                write_glyph_path(font, hg, hw, int(round(upem)), int(round(upem)), vert_origin_y)
                write_glyph_path(font, vg, vw, int(round(upem)), int(round(upem)), vert_origin_y)
                vert_map[hg] = vg
                for wg in wave_glyphs:
                    dlig_map[(wg, wg)] = hg
                    vwg = vert_map.get(wg)
                    if vwg:
                        dlig_post_vert[(vwg, vwg)] = vg
                # 兼容混打 〜～ 与 ～〜
                if len(wave_glyphs) == 2:
                    dlig_map[(wave_glyphs[0], wave_glyphs[1])] = hg
                    dlig_map[(wave_glyphs[1], wave_glyphs[0])] = hg
                generated_info.append({"input": "〜〜", "glyph": hg, "v_glyph": vg, "kind": "wave"})

    # 4. 不断开长破折号 ——
    if cfg.get("long_dash", False):
        dash_glyphs: list[str] = []
        for cp in (0x2014, 0x2015):  # — 和 ―
            dg = cmap.get(cp)
            if dg and dg not in dash_glyphs and get_glyph_bounds(font, dg):
                dash_glyphs.append(dg)
        if dash_glyphs:
            res = _build_long_dash_paths(glyph_to_path(font, dash_glyphs[0]), upem, vert_origin_y)
            if res:
                hd, vd = res
                two_em = int(round(2.0 * upem))
                hg = unique_glyph_name(font, "nk_longdash")
                vg = unique_glyph_name(font, "nk_longdash.vert")
                write_glyph_path(font, hg, hd, two_em, two_em, vert_origin_y)
                write_glyph_path(font, vg, vd, int(round(upem)), two_em, vert_origin_y)
                vert_map[hg] = vg
                for dg in dash_glyphs:
                    dlig_map[(dg, dg)] = hg
                    vdg = vert_map.get(dg)
                    if vdg:
                        dlig_post_vert[(vdg, vdg)] = vg
                generated_info.append({"input": "——", "glyph": hg, "v_glyph": vg, "kind": "dash"})

    # 5. 均匀 6 点省略号 ……
    if cfg.get("six_dot_ellipsis", False):
        eg = cmap.get(0x2026)  # …
        if eg and get_glyph_bounds(font, eg):
            res = _build_six_dot_ellipsis_paths(glyph_to_path(font, eg), upem, vert_origin_y)
            if res:
                he, ve = res
                two_em = int(round(2.0 * upem))
                hg = unique_glyph_name(font, "nk_ellipsis6")
                vg = unique_glyph_name(font, "nk_ellipsis6.vert")
                write_glyph_path(font, hg, he, two_em, two_em, vert_origin_y)
                write_glyph_path(font, vg, ve, int(round(upem)), two_em, vert_origin_y)
                vert_map[hg] = vg
                dlig_map[(eg, eg)] = hg
                veg = vert_map.get(eg)
                if veg:
                    dlig_post_vert[(veg, veg)] = vg
                generated_info.append({"input": "……", "glyph": hg, "v_glyph": vg, "kind": "ellipsis"})

    return (
        ss01_map if ss01_map else None,
        dlig_map if dlig_map else None,
        dlig_post_vert,
        {
            "applied": True,
            "count": len(generated_info),
            "generated": generated_info,
        },
    )


def build_ligatures_preview_data(
    mod_font: TTFont,
    recipe: dict[str, Any],
    vert_origin_y: float,
) -> dict[str, Any]:
    """为前端「连字」标签页返回每个组合的 SVG 预览与开关状态。"""
    upem = float(mod_font["head"].unitsPerEm)
    em_bottom = vert_origin_y - upem
    cmap = mod_font.getBestCmap() or {}
    dlig_map = read_ligature_map(mod_font, "dlig")
    ss01_map = read_single_subst_map(mod_font, "ss01")
    vert_map = read_single_subst_map(mod_font, "vert")
    lcfg = recipe.get("ligatures", {})
    enabled_set = set(lcfg.get("combos", []))

    ex_g = cmap.get(ord("！"))
    q_g = cmap.get(ord("？"))
    has_ex = ex_g is not None
    has_q = q_g is not None

    exclaim_cards: list[dict[str, Any]] = []
    for combo in ALL_EXCLAIM_COMBOS:
        available = (("！" not in combo or has_ex) and ("？" not in combo or has_q))
        svg_d = ""
        adv_w = int(round(upem))
        active = False
        if available:
            seq = tuple(ex_g if ch == "！" else q_g for ch in combo)
            out_g = dlig_map.get(seq)
            if out_g:
                svg_d = glyph_to_svg_d(mod_font, out_g)
                adv_w = mod_font["hmtx"].metrics.get(out_g, (int(round(upem)), 0))[0]
                active = True
        exclaim_cards.append({
            "combo": combo,
            "length": len(combo),
            "checked": combo in enabled_set,
            "available": available,
            "active": active,
            "adv_w": adv_w,
            "svg_d": svg_d,
        })

    ss01_preview = ""
    if ex_g and ex_g in ss01_map:
        ss01_preview = glyph_to_svg_d(mod_font, ss01_map[ex_g])

    special_cards: list[dict[str, Any]] = []
    # 长波浪
    wg = cmap.get(0x301C) or cmap.get(0xFF5E)
    w_out = dlig_map.get((wg, wg)) if wg else None
    w_vout = vert_map.get(w_out) if w_out else None
    special_cards.append({
        "key": "long_wave",
        "label": "长波浪",
        "input": "〜〜 / ～～",
        "desc": "两连波浪合成为无缝长波浪（竖排自动切竖向）",
        "checked": bool(lcfg.get("long_wave", True)),
        "available": wg is not None,
        "h_svg_d": glyph_to_svg_d(mod_font, w_out) if w_out else "",
        "v_svg_d": glyph_to_svg_d(mod_font, w_vout) if w_vout else "",
        "span_em": 1,
    })

    dg = cmap.get(0x2014) or cmap.get(0x2015)
    d_out = dlig_map.get((dg, dg)) if dg else None
    d_vout = vert_map.get(d_out) if d_out else None
    special_cards.append({
        "key": "long_dash",
        "label": "无缝长破折号",
        "input": "——",
        "desc": "消除双破折号中间的断缝（占 2 格）",
        "checked": bool(lcfg.get("long_dash", False)),
        "available": dg is not None,
        "h_svg_d": glyph_to_svg_d(mod_font, d_out) if d_out else "",
        "v_svg_d": glyph_to_svg_d(mod_font, d_vout) if d_vout else "",
        "span_em": 2,
    })

    eg = cmap.get(0x2026)
    e_out = dlig_map.get((eg, eg)) if eg else None
    e_vout = vert_map.get(e_out) if e_out else None
    special_cards.append({
        "key": "six_dot_ellipsis",
        "label": "均匀 6 点省略号",
        "input": "……",
        "desc": "重排为点距严格相等的 6 点（占 2 格）",
        "checked": bool(lcfg.get("six_dot_ellipsis", False)),
        "available": eg is not None,
        "h_svg_d": glyph_to_svg_d(mod_font, e_out) if e_out else "",
        "v_svg_d": glyph_to_svg_d(mod_font, e_vout) if e_vout else "",
        "span_em": 2,
    })

    return {
        "upem": upem,
        "em_top": round(vert_origin_y, 1),
        "em_bottom": round(em_bottom, 1),
        "has_exclaim": has_ex,
        "has_question": has_q,
        "ss01_preview_d": ss01_preview,
        "exclaim_cards": exclaim_cards,
        "special_cards": special_cards,
    }
