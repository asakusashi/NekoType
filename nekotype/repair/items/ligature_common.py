"""连字与替代集修改项共用工具与组合常量（O4 拆分自 ligature_items.py）。"""

from __future__ import annotations

import hashlib
import random

import pathops
from fontTools.ttLib import TTFont

from nekotype.shared.glyph_ops import (
    compensate_stroke_x,
    get_glyph_bounds,
    get_path_bounds,
    rotate_path_rigid,
    scale_path,
    translate_path,
    union_paths,
)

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
