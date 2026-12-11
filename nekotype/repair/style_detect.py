"""
修字台风格识别与竖排基准线计算（style_detect）
- 沿用原 detect_font_style 算法，改为输出「推荐规则 + 信心度 + 理由」
- 标准模式竖排基准线改为规范要求的 hhea 中线 (ascent + descent) / 2
- 手写模式竖排基准线使用实测代表汉字墨迹平均中心
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from fontTools.ttLib import TTFont

from nekotype.shared.glyph_ops import estimate_stroke_thickness, get_glyph_bounds

PROBE_CHARS = (
    "的一是不了人我在有他这为之大来以个中上们到说国和地也子时道出而要于就下得可"
    "你年生自会那后能对着事其里所去行过家十用发天如然作方成者多日都三小军二无同么"
    "经法当起与好看学进种将还分此心前面又定见只主没公从明月山水木火土金文字声色"
    "风雨花草星云海空心手口目耳鼻足"
)


def detect_font_style(font: TTFont) -> dict[str, Any]:
    """统计代表汉字墨迹中心离散度、字身波动和笔画粗细 CV，给出推荐规则与理由。"""
    upem = float(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}

    cx_vals: list[float] = []
    cy_vals: list[float] = []
    w_vals: list[float] = []
    h_vals: list[float] = []
    glyph_names: list[str] = []

    for ch in PROBE_CHARS:
        g = cmap.get(ord(ch))
        if not g:
            continue
        b = get_glyph_bounds(font, g)
        if not b:
            continue
        x0, y0, x1, y1 = b
        w = (x1 - x0) / upem
        h = (y1 - y0) / upem
        if w < 0.35 or h < 0.35:
            continue
        cx_vals.append(((x0 + x1) / 2.0) / upem)
        cy_vals.append(((y0 + y1) / 2.0) / upem)
        w_vals.append(w)
        h_vals.append(h)
        glyph_names.append(g)

    hhea = font["hhea"]
    hhea_mid_y = (float(hhea.ascent) + float(hhea.descent)) / 2.0

    if len(cx_vals) < 12:
        return {
            "recommended": "standard",
            "confidence": "低",
            "sample_count": len(cx_vals),
            "center_std_units": 0.0,
            "size_std_units": 0.0,
            "stroke_cv": 0.0,
            "hhea_mid_y": round(hhea_mid_y, 1),
            "mean_ink_cy": round(hhea_mid_y, 1),
            "reason": "样本汉字较少，默认推荐「标准规则」。",
        }

    cx_std = statistics.pstdev(cx_vals) * 1000.0
    cy_std = statistics.pstdev(cy_vals) * 1000.0
    center_std = math.hypot(cx_std, cy_std)
    size_std = math.hypot(statistics.pstdev(w_vals), statistics.pstdev(h_vals)) * 1000.0
    mean_cy = statistics.mean(cy_vals) * upem

    thicknesses = estimate_stroke_thickness(font, glyph_names[:45])
    stroke_cv = 0.0
    if len(thicknesses) >= 10:
        m_th = statistics.mean(thicknesses)
        if m_th > 1.0:
            stroke_cv = statistics.pstdev(thicknesses) / m_th

    score = 0
    reasons: list[str] = []
    if center_std >= 32.0:
        score += 2
        reasons.append(f"墨迹中心离散度较大（{center_std:.1f}u）")
    elif center_std >= 23.0:
        score += 1
        reasons.append(f"墨迹中心略松散（{center_std:.1f}u）")
    else:
        reasons.append(f"墨迹中心规整（{center_std:.1f}u）")

    if size_std >= 88.0:
        score += 1
        reasons.append(f"字身宽高起伏明显（{size_std:.1f}u）")

    if stroke_cv >= 0.22:
        score += 1
        reasons.append(f"笔画粗细波动明显（CV {stroke_cv:.2f}）")

    recommended = "handwriting" if score >= 2 else "standard"
    confidence = "高" if (score >= 3 or score == 0) else "中"
    label = "手写规则" if recommended == "handwriting" else "标准规则"
    return {
        "recommended": recommended,
        "confidence": confidence,
        "sample_count": len(cx_vals),
        "center_std_units": round(center_std, 1),
        "size_std_units": round(size_std, 1),
        "stroke_cv": round(stroke_cv, 3),
        "hhea_mid_y": round(hhea_mid_y, 1),
        "mean_ink_cy": round(mean_cy, 1),
        "reason": f"推荐：{label}（置信度：{confidence}）· {'；'.join(reasons)}",
    }


def compute_vert_origin_y(
    font: TTFont,
    baseline_mode: str = "hhea_mid",
    style_info: dict[str, Any] | None = None,
) -> tuple[float, dict[str, Any]]:
    """
    计算全局唯一的 vertOriginY（竖排格子上沿 Y 坐标）：
    - hhea_mid：以 hhea 中线 (ascent + descent) / 2 为中心（vertOriginY = hhea_mid + 0.5 * upem）
    - ink_center：以实测代表汉字墨迹平均中心为中心（vertOriginY = mean_ink_cy + 0.5 * upem）
    """
    upem = float(font["head"].unitsPerEm)
    hhea = font["hhea"]
    hhea_mid = (float(hhea.ascent) + float(hhea.descent)) / 2.0

    if baseline_mode == "ink_center":
        info = style_info or detect_font_style(font)
        if info.get("sample_count", 0) >= 12:
            mid_y = float(info["mean_ink_cy"])
            v_origin = mid_y + 0.5 * upem
            return v_origin, {
                "mode": "ink_center",
                "vert_origin_y": round(v_origin, 1),
                "em_bottom": round(v_origin - upem, 1),
                "midline_y": round(mid_y, 1),
                "sample_count": int(info["sample_count"]),
            }

    v_origin = hhea_mid + 0.5 * upem
    return v_origin, {
        "mode": "hhea_mid",
        "vert_origin_y": round(v_origin, 1),
        "em_bottom": round(v_origin - upem, 1),
        "midline_y": round(hhea_mid, 1),
        "sample_count": 0,
    }
