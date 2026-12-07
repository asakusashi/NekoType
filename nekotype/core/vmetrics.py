"""
模块 1：竖排度量与 GPOS 间距（vmetrics）
- 统一 tsb（按标准字身框 -120..880 或手写常用字平均墨迹中心计算唯一 vertOriginY）
- 修复 vhea 正负号、空白字竖排宽度、可选横排 lineGap
- 生成 GPOS vpal（竖排松紧比例间距）与 vhal / vkrn（连续标点收紧）
"""

from __future__ import annotations

import statistics
from typing import Any

from fontTools.ttLib import TTFont, newTable

from nekotype.core.glyph_ops import get_glyph_bounds
from nekotype.core.ruler import load_common_chars

# 竖排中上半格有墨迹（下半留白）的标点：闭括号 + 句读点
TOP_OCCUPIED_CHARS = "、。，．」』）》〉】〕〗｝］”’"
# 竖排中下半格有墨迹（上半留白）的标点：开括号 + 开引号
BOTTOM_OCCUPIED_CHARS = "「『（《〈【〔〖｛［“‘"
# 居中标点（紧邻闭括号或句读点时也可略收）
MID_PUNCT_CHARS = "！？：；・"


def compute_vert_origin_y(font: TTFont, baseline_mode: str = "standard_em") -> tuple[float, dict[str, Any]]:
    """
    计算全局唯一的 vertOriginY（即每个字竖排格子上沿在字体 Y 轴上的坐标）。
    OpenType 关系：tsb = round(vertOriginY - yMax)
    """
    upem = float(font["head"].unitsPerEm)
    standard_top = 0.88 * upem

    if baseline_mode != "mean_ink":
        return standard_top, {
            "mode": "standard_em",
            "vert_origin_y": round(standard_top, 1),
            "em_bottom": round(standard_top - upem, 1),
            "midline_y": round(standard_top - 0.5 * upem, 1),
            "sample_count": 0,
        }

    cmap = font.getBestCmap() or {}
    probes = load_common_chars().get("probe_chars", "")
    cy_list: list[float] = []
    for ch in probes:
        g = cmap.get(ord(ch))
        if not g:
            continue
        b = get_glyph_bounds(font, g)
        if not b:
            continue
        w = b[2] - b[0]
        h = b[3] - b[1]
        if w < 0.32 * upem or h < 0.32 * upem:
            continue
        cy_list.append((b[1] + b[3]) / 2.0)

    if len(cy_list) < 10:
        return standard_top, {
            "mode": "standard_em_fallback",
            "vert_origin_y": round(standard_top, 1),
            "em_bottom": round(standard_top - upem, 1),
            "midline_y": round(standard_top - 0.5 * upem, 1),
            "sample_count": len(cy_list),
        }

    mean_cy = statistics.mean(cy_list)
    v_origin = mean_cy + 0.5 * upem
    return v_origin, {
        "mode": "mean_ink",
        "vert_origin_y": round(v_origin, 1),
        "em_bottom": round(v_origin - upem, 1),
        "midline_y": round(mean_cy, 1),
        "sample_count": len(cy_list),
    }


def ensure_vhea_vmtx(font: TTFont) -> None:
    """若字体缺少 vhea 或 vmtx，则创建符合 OpenType 1.0/1.1 规范的基础表。"""
    upem = int(font["head"].unitsPerEm)
    half = upem // 2
    if "vhea" not in font:
        vh = newTable("vhea")
        vh.tableVersion = 0x00010000
        vh.ascent = half
        vh.descent = -(upem - half)
        vh.lineGap = 0
        vh.advanceHeightMax = upem
        vh.minTopSideBearing = 0
        vh.minBottomSideBearing = 0
        vh.yMaxExtent = upem
        vh.caretSlopeRise = 0
        vh.caretSlopeRun = 1
        vh.caretOffset = 0
        vh.reserved0 = 0
        vh.reserved1 = 0
        vh.reserved2 = 0
        vh.reserved3 = 0
        vh.metricDataFormat = 0
        vh.numberOfVMetrics = len(font.getGlyphOrder())
        font["vhea"] = vh

    if "vmtx" not in font:
        vm = newTable("vmtx")
        vm.metrics = {gn: (upem, 0) for gn in font.getGlyphOrder()}
        font["vmtx"] = vm


def apply_vertical_metrics(
    font: TTFont,
    cfg: dict[str, Any],
    vert_origin_y: float,
) -> dict[str, Any]:
    """
    应用模块 1 的表级度量修复（vhea / vmtx / 可选 hhea.lineGap）。
    返回修复统计摘要。
    """
    if not cfg.get("enabled", True):
        return {"applied": False}

    upem = int(font["head"].unitsPerEm)
    ensure_vhea_vmtx(font)
    vh = font["vhea"]
    vm = font["vmtx"].metrics
    glyf = font["glyf"]
    cmap = font.getBestCmap() or {}
    order = font.getGlyphOrder()

    updated_tsb = 0
    fixed_blank = 0
    fixed_vhea = False
    fixed_linegap = False

    if cfg.get("fix_vhea_sign", True):
        half = upem // 2
        if vh.ascent <= 0:
            vh.ascent = half
            fixed_vhea = True
        if vh.descent > 0:
            vh.descent = -abs(int(vh.descent))
            fixed_vhea = True
        elif vh.descent == 0:
            vh.descent = -(upem - half)
            fixed_vhea = True

    if cfg.get("fix_tsb", True):
        for gn in order:
            old_adv, old_tsb = vm.get(gn, (upem, 0))
            adv = old_adv if old_adv > 0 else upem
            g = glyf[gn] if gn in glyf else None
            has_ink = g is not None and g.numberOfContours != 0
            if has_ink:
                # 优先使用已算好的精确 yMax（若尚未计算则 recalcBounds）
                if not hasattr(g, "yMax"):
                    g.recalcBounds(glyf)
                y_max = getattr(g, "yMax", None)
                if y_max is None:
                    b = get_glyph_bounds(font, gn)
                    y_max = b[3] if b else None
                if y_max is not None:
                    new_tsb = int(round(vert_origin_y - float(y_max)))
                    if new_tsb != old_tsb or adv != old_adv:
                        updated_tsb += 1
                    vm[gn] = (int(adv), new_tsb)
                else:
                    vm[gn] = (int(adv), 0)
            else:
                vm[gn] = (int(adv), 0)

    if cfg.get("fix_blank_advance", True):
        blank_targets: list[tuple[str, int]] = [(".notdef", upem)]
        if 0x3000 in cmap:
            blank_targets.append((cmap[0x3000], upem))
        if 0x0020 in cmap:
            space_g = cmap[0x0020]
            h_aw = font["hmtx"].metrics.get(space_g, (upem // 2, 0))[0]
            blank_targets.append((space_g, max(int(h_aw), upem // 3)))
        for gn, target_adv in blank_targets:
            if gn in vm and vm[gn][0] <= 0:
                vm[gn] = (int(target_adv), 0)
                fixed_blank += 1

    # 同步所有字形都在 vmtx 中，并让 fontTools 保存时重算 vhea 极值
    for gn in order:
        if gn not in vm:
            vm[gn] = (upem, 0)
    vh.numberOfVMetrics = len(order)

    if cfg.get("fix_h_linegap", False):
        target_gap = max(0, int(cfg.get("target_h_linegap", 0)))
        if font["hhea"].lineGap != target_gap:
            font["hhea"].lineGap = target_gap
            if "OS/2" in font:
                font["OS/2"].sTypoLineGap = target_gap
            fixed_linegap = True

    return {
        "applied": True,
        "vert_origin_y": round(vert_origin_y, 1),
        "updated_tsb": updated_tsb,
        "fixed_vhea": fixed_vhea,
        "fixed_blank": fixed_blank,
        "fixed_linegap": fixed_linegap,
    }


def build_vertical_gpos_data(
    font: TTFont,
    cfg: dict[str, Any],
    vert_map: dict[str, str],
    vert_origin_y: float,
) -> tuple[dict[str, tuple[int, int]] | None, dict[str, tuple[int, int]] | None, dict[tuple[str, str], int] | None]:
    """
    计算 GPOS 的 vpal（竖排比例松紧）、vhal（标点半角化）、vkrn（连续标点收紧）。
    注意 OpenType 竖排坐标约定：
      - YPlacement > 0 向上微移字形
      - YAdvance < 0   缩短竖排前进高度（收紧字距）
    """
    if not cfg.get("enabled", True):
        return None, None, None

    upem = float(font["head"].unitsPerEm)
    em_bottom = vert_origin_y - upem
    cmap = font.getBestCmap() or {}
    glyf = font["glyf"]
    vm = font["vmtx"].metrics if "vmtx" in font else {}

    vpal_map: dict[str, tuple[int, int]] | None = None
    vhal_map: dict[str, tuple[int, int]] | None = None
    vkrn_pairs: dict[tuple[str, str], int] | None = None

    # 1. vpal：按实际墨迹上下留白比例收紧（汉字、假名及常用全角符号）
    vpal_strength = float(cfg.get("vpal_strength", 0.0))
    if cfg.get("vpal_enabled", False) and vpal_strength > 0.01:
        vpal_map = {}
        min_pad = 0.055 * upem  # 至少保留 5.5% 呼吸间隙，避免上下字撞在一起
        max_trim_side = 0.22 * upem
        for cp, gn in cmap.items():
            # 覆盖假名 + CJK 汉字（不含标点，标点留给 vhal/vkrn，避免句号过紧）
            is_cjk_or_kana = (
                0x3040 <= cp <= 0x30FF
                or 0x3400 <= cp <= 0x4DBF
                or 0x4E00 <= cp <= 0x9FFF
                or 0xF900 <= cp <= 0xFAFF
            )
            if not is_cjk_or_kana:
                continue
            target_g = vert_map.get(gn, gn)
            g_obj = glyf.get(target_g)
            if g_obj is None or g_obj.numberOfContours == 0:
                continue
            if not hasattr(g_obj, "yMax"):
                g_obj.recalcBounds(glyf)
            y_min = float(getattr(g_obj, "yMin", em_bottom))
            y_max = float(getattr(g_obj, "yMax", vert_origin_y))
            v_adv = float(vm.get(target_g, (int(upem), 0))[0])
            if v_adv < 0.8 * upem:
                continue
            # 极矮汉字如「一」「二」限制最大收紧量，保持视觉节奏
            ink_h = y_max - y_min
            if ink_h < 0.18 * upem:
                continue
            top_gap = max(0.0, vert_origin_y - y_max - min_pad)
            bot_gap = max(0.0, y_min - em_bottom - min_pad)
            trim_top = min(max_trim_side, top_gap * vpal_strength * 0.72)
            trim_bot = min(max_trim_side, bot_gap * vpal_strength * 0.72)
            yp = int(round(trim_top))
            ya = -int(round(trim_top + trim_bot))
            if abs(ya) >= 8:
                vpal_map[target_g] = (yp, ya)

    # 2. vhal + vkrn：连续标点收紧（如 」。 ！」 。」 ）」 ）（ 等）
    sq = float(cfg.get("punct_squeeze_strength", 0.0))
    if cfg.get("punct_squeeze_enabled", False) and sq > 0.01:
        vhal_map = {}
        vkrn_pairs = {}

        def resolve_vglyphs(chars: str) -> list[str]:
            out: list[str] = []
            seen: set[str] = set()
            for ch in chars:
                g = cmap.get(ord(ch))
                if not g:
                    continue
                vg = vert_map.get(g, g)
                if vg not in seen:
                    seen.add(vg)
                    out.append(vg)
            return out

        top_gs = resolve_vglyphs(TOP_OCCUPIED_CHARS)
        bot_gs = resolve_vglyphs(BOTTOM_OCCUPIED_CHARS)
        mid_gs = resolve_vglyphs(MID_PUNCT_CHARS)

        half_trim = int(round(0.46 * upem * sq))
        gentle_trim = int(round(0.28 * upem * sq))

        for g in top_gs:
            # 墨迹在上半格，直接缩短下半格 advance
            b = get_glyph_bounds(font, g)
            if b:
                free_bot = max(0.0, b[1] - em_bottom - 0.06 * upem)
                t = int(round(min(free_bot, half_trim)))
                if t >= 20:
                    vhal_map[g] = (0, -t)
        for g in bot_gs:
            # 墨迹在下半格，上移并缩短上半格 advance
            b = get_glyph_bounds(font, g)
            if b:
                free_top = max(0.0, vert_origin_y - b[3] - 0.06 * upem)
                t = int(round(min(free_top, half_trim)))
                if t >= 20:
                    vhal_map[g] = (t, -t)

        # vkrn 连续标点对：
        # 情况 A：上半格标点（」。）紧跟 上半格标点（」。）或 下半格标点（「（），缩短第一个标点的下半留白
        for g1 in top_gs:
            t1 = -vhal_map[g1][1] if g1 in vhal_map else 0
            if t1 < 20:
                continue
            for g2 in top_gs:
                vkrn_pairs[(g1, g2)] = -t1
            for g2 in bot_gs:
                # 例如 」「 ：两个空白相邻，最多收 0.55 em
                t2 = -vhal_map[g2][1] if g2 in vhal_map else 0
                vkrn_pairs[(g1, g2)] = -min(int(round(0.56 * upem * sq)), max(t1, int((t1 + t2) * 0.6)))
            for g2 in mid_gs:
                vkrn_pairs[(g1, g2)] = -min(t1, gentle_trim)

        # 情况 B：居中标点（！？）紧跟 闭括号（」』））：略微收紧
        for g1 in mid_gs:
            for g2 in top_gs:
                b1 = get_glyph_bounds(font, g1)
                if b1:
                    free_bot = max(0.0, b1[1] - em_bottom - 0.05 * upem)
                    t = int(round(min(free_bot + 0.08 * upem * sq, gentle_trim)))
                    if t >= 20:
                        vkrn_pairs[(g1, g2)] = -t

        # 情况 C：双开括号（（「）：略收第一个
        for g1 in bot_gs:
            for g2 in bot_gs:
                t2 = -vhal_map[g2][1] if g2 in vhal_map else 0
                if t2 >= 20:
                    vkrn_pairs[(g1, g2)] = -int(round(t2 * 0.65))

    return vpal_map, vhal_map, vkrn_pairs
