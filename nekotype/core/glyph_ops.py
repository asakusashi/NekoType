"""
共享底层字形引擎（glyph_ops）
负责：轮廓读取（含复合字形分解）、精确包围盒、几何变换、
笔画粗细补偿、skia-pathops 布尔合并、TrueType 二次贝塞尔写回、SVG 路径导出。
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

import pathops
from fontTools.misc.transform import Transform
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph

BBox = tuple[float, float, float, float]


def get_glyph_bounds(font: TTFont, glyph_name: str) -> BBox | None:
    """计算字形的精确曲线包围盒 (xMin, yMin, xMax, yMax)；空字形返回 None。"""
    gs = font.getGlyphSet()
    if glyph_name not in gs:
        return None
    bp = BoundsPen(gs)
    gs[glyph_name].draw(bp)
    if not bp.bounds:
        return None
    x0, y0, x1, y1 = bp.bounds
    if x1 <= x0 and y1 <= y0:
        return None
    return (float(x0), float(y0), float(x1), float(y1))


def get_path_bounds(path: pathops.Path) -> BBox | None:
    """返回 pathops.Path 的精确包围盒 (xMin, yMin, xMax, yMax)。"""
    bounds = path.bounds
    if not bounds:
        return None
    x0, y0, x1, y1 = bounds
    if (x1 - x0) <= 1e-4 and (y1 - y0) <= 1e-4:
        return None
    return (float(x0), float(y0), float(x1), float(y1))


def glyph_to_path(font: TTFont, glyph_name: str, transform: Transform | None = None) -> pathops.Path:
    """把 TrueType 字形（自动展开复合字形）读成 pathops.Path。"""
    gs = font.getGlyphSet()
    p = pathops.Path()
    if glyph_name not in gs:
        return p
    rec = DecomposingRecordingPen(gs)
    gs[glyph_name].draw(rec)
    pen = p.getPen()
    if transform is not None:
        pen = TransformPen(pen, transform)
    rec.replay(pen)
    return p


def glyph_to_contours(font: TTFont, glyph_name: str) -> list[dict[str, Any]]:
    """
    将字形拆分为独立轮廓列表，每条轮廓包含：
    - index: 索引
    - path: pathops.Path
    - bbox: (x0, y0, x1, y1)
    - area: 有符号近似面积（用于区分外轮廓与孔洞）
    - cx, cy: 中心点
    - svg_d: SVG path 字符串（字体原始 Y 向上坐标系）
    """
    full = glyph_to_path(font, glyph_name)
    contours: list[dict[str, Any]] = []
    for idx, sub in enumerate(full.contours):
        bounds = get_path_bounds(sub)
        if not bounds:
            continue
        x0, y0, x1, y1 = bounds
        area = _approx_contour_area(sub)
        contours.append(
            {
                "index": idx,
                "path": sub,
                "bbox": bounds,
                "area": area,
                "cx": (x0 + x1) / 2.0,
                "cy": (y0 + y1) / 2.0,
                "svg_d": path_to_svg_d(sub),
            }
        )
    return contours


def _approx_contour_area(contour: pathops.Path) -> float:
    """用多边形鞋带公式估算轮廓有符号面积（TrueType 顺时针外轮廓在 Y 向上坐标为负）。"""
    pts: list[tuple[float, float]] = []
    for verb, verb_pts in contour:
        if verb in (pathops.PathVerb.MOVE, pathops.PathVerb.LINE):
            pts.append(verb_pts[-1])
        elif verb == pathops.PathVerb.QUAD:
            pts.append(verb_pts[0])
            pts.append(verb_pts[1])
        elif verb == pathops.PathVerb.CUBIC:
            pts.append(verb_pts[0])
            pts.append(verb_pts[1])
            pts.append(verb_pts[2])
    if len(pts) < 3:
        return 0.0
    acc = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return 0.5 * acc


def transform_path(path: pathops.Path, t: Transform) -> pathops.Path:
    """对 pathops.Path 应用仿射变换并返回新 Path。"""
    out = pathops.Path()
    pen = TransformPen(out.getPen(), t)
    path.draw(pen)
    return out


def translate_path(path: pathops.Path, dx: float, dy: float) -> pathops.Path:
    if abs(dx) < 1e-4 and abs(dy) < 1e-4:
        return pathops.Path(path)
    return transform_path(path, Transform(1, 0, 0, 1, dx, dy))


def scale_path(
    path: pathops.Path,
    sx: float,
    sy: float,
    pivot: tuple[float, float] = (0.0, 0.0),
) -> pathops.Path:
    px, py = pivot
    t = Transform().translate(px, py).scale(sx, sy).translate(-px, -py)
    return transform_path(path, t)


def rotate_path_deg(
    path: pathops.Path,
    deg_ccw: float,
    pivot: tuple[float, float] = (0.0, 0.0),
) -> pathops.Path:
    """绕 pivot 旋转（正值为逆时针，-90 为顺时针 90°）。"""
    px, py = pivot
    rad = math.radians(deg_ccw)
    t = Transform().translate(px, py).rotate(rad).translate(-px, -py)
    return transform_path(path, t)


def shear_path_x(
    path: pathops.Path,
    deg: float,
    pivot: tuple[float, float] = (0.0, 0.0),
) -> pathops.Path:
    """绕 pivot 水平倾斜（正值顶部向右倾，适合斜感叹号）。"""
    px, py = pivot
    tan_v = math.tan(math.radians(deg))
    t = Transform().translate(px, py).skew(math.radians(deg), 0).translate(-px, -py)
    # 避免极小角度浮点噪声
    if abs(tan_v) < 1e-5:
        return pathops.Path(path)
    return transform_path(path, t)


def simplify_path(path: pathops.Path, fix_winding: bool = True) -> pathops.Path:
    """使用 skia-pathops 简化重叠路径并规范 TrueType 绕向（外轮廓顺时针）。"""
    if len(path) == 0:
        return pathops.Path()
    try:
        simplified = pathops.simplify(path, clockwise=True, fix_winding=fix_winding)
        if simplified is not None and len(simplified) > 0:
            return simplified
    except pathops.PathOpsError:
        pass
    return pathops.Path(path)


def union_paths(paths: Sequence[pathops.Path], simplify: bool = True) -> pathops.Path:
    """将多个路径做布尔并集（skia-pathops），自动消除重叠区域。"""
    non_empty = [p for p in paths if len(p) > 0]
    if not non_empty:
        return pathops.Path()
    if len(non_empty) == 1:
        return simplify_path(non_empty[0]) if simplify else pathops.Path(non_empty[0])
    if not simplify:
        merged = pathops.Path()
        pen = merged.getPen()
        for p in non_empty:
            p.draw(pen)
        return merged
    try:
        # 先规范各分量绕向，再统一求并集
        cleaned = []
        for p in non_empty:
            try:
                cp = pathops.simplify(p, clockwise=True, fix_winding=True)
                cleaned.append(cp if len(cp) > 0 else p)
            except pathops.PathOpsError:
                cleaned.append(p)
        result = pathops.Path()
        pathops.union(cleaned, result.getPen(), fix_winding=True, clockwise=True)
        result = pathops.simplify(result, clockwise=True, fix_winding=True)
        if len(result) > 0:
            return result
    except pathops.PathOpsError:
        pass
    # 回退：直接叠加轮廓
    merged = pathops.Path()
    pen = merged.getPen()
    for p in non_empty:
        p.draw(pen)
    return merged


def compensate_stroke_x(path: pathops.Path, delta_x: float) -> pathops.Path:
    """
    水平笔画粗细补偿（用于标准字体感叹号/问号横向压缩后避免竖笔变细）。
    通过左右微移 ±delta_x/2 并与原轮廓求并集实现平滑增粗，避免尖角爆出。
    """
    if delta_x <= 0.8 or len(path) == 0:
        return pathops.Path(path)
    half = min(delta_x / 2.0, 22.0)
    left = translate_path(path, -half, 0.0)
    right = translate_path(path, half, 0.0)
    return union_paths([left, path, right], simplify=True)


def path_to_tt_glyph(path: pathops.Path, max_err: float = 1.0) -> Glyph:
    """将 pathops.Path 转回 TrueType 二次贝塞尔 Glyph（坐标取整并重算边界）。"""
    tt_pen = TTGlyphPen(None)
    if len(path) > 0:
        cu2qu_pen = Cu2QuPen(tt_pen, max_err=max_err, reverse_direction=False)
        path.draw(cu2qu_pen)
    glyph = tt_pen.glyph(dropImpliedOnCurves=True)
    return glyph


def path_to_svg_d(path: pathops.Path, precision: int = 1) -> str:
    """导出 SVG path `d` 字符串（字体 Y 向上坐标，前端用 scale(1,-1) 渲染）。"""
    if len(path) == 0:
        return ""
    fmt = f"%.{precision}f"
    pen = SVGPathPen(None, ntos=lambda v: _fmt_num(v, fmt))
    path.draw(pen)
    return pen.getCommands()


def glyph_to_svg_d(font: TTFont, glyph_name: str, precision: int = 1) -> str:
    """直接将字体中某字形导出为 SVG path `d` 字符串。"""
    gs = font.getGlyphSet()
    if glyph_name not in gs:
        return ""
    fmt = f"%.{precision}f"
    pen = SVGPathPen(gs, ntos=lambda v: _fmt_num(v, fmt))
    gs[glyph_name].draw(pen)
    return pen.getCommands()


def _fmt_num(v: float, fmt: str) -> str:
    s = fmt % v
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def ensure_writable_post(font: TTFont) -> None:
    """确保 post 表支持新增自定义字形名（格式 2.0 或 3.0）。"""
    if "post" not in font:
        return
    post = font["post"]
    if post.formatType not in (2.0, 3.0):
        post.formatType = 2.0
        post.extraNames = []
        post.mapping = {}


def unique_glyph_name(font: TTFont, base: str) -> str:
    """生成一个字体中尚不存在的安全字形名。"""
    existing = set(font.getGlyphOrder())
    safe = "".join(ch if (ch.isalnum() or ch in "._") else "_" for ch in base)
    if not safe:
        safe = "nk_glyph"
    if safe not in existing:
        return safe
    idx = 1
    while f"{safe}_{idx}" in existing:
        idx += 1
    return f"{safe}_{idx}"


def write_glyph_path(
    font: TTFont,
    glyph_name: str,
    path: pathops.Path,
    advance_width: int,
    vert_advance: int | None = None,
    vert_origin_y: float | None = None,
    simplify_before_write: bool = False,
    max_err: float = 1.0,
) -> str:
    """
    将 pathops.Path 写入 font['glyf']（新建或覆盖），同步更新 glyphOrder、hmtx、vmtx、maxp。
    """
    ensure_writable_post(font)
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    upem = int(font["head"].unitsPerEm)

    final_path = simplify_path(path) if simplify_before_write else path
    glyph = path_to_tt_glyph(final_path, max_err=max_err)

    order = font.getGlyphOrder()
    if glyph_name not in order:
        order.append(glyph_name)
        font.setGlyphOrder(order)

    glyf[glyph_name] = glyph
    glyph.recalcBounds(glyf)

    if glyph.numberOfContours > 0:
        lsb = int(round(glyph.xMin))
        y_max = int(round(glyph.yMax))
    else:
        lsb = 0
        y_max = 0

    hmtx.metrics[glyph_name] = (int(round(advance_width)), lsb)

    if "vmtx" in font:
        v_adv = int(round(vert_advance if vert_advance is not None else upem))
        if glyph.numberOfContours > 0 and vert_origin_y is not None:
            tsb = int(round(vert_origin_y - y_max))
        else:
            tsb = 0
        font["vmtx"].metrics[glyph_name] = (v_adv, tsb)

    font["maxp"].numGlyphs = len(font.getGlyphOrder())
    return glyph_name


def clone_glyph_transformed(
    font: TTFont,
    src_glyph: str,
    dst_glyph: str,
    transform: Transform,
    advance_width: int | None = None,
    vert_advance: int | None = None,
    vert_origin_y: float | None = None,
) -> str:
    """将源字形做几何变换后写入目标字形名（不修改源字形，保留原字形平滑度）。"""
    path = glyph_to_path(font, src_glyph, transform=transform)
    aw = advance_width if advance_width is not None else font["hmtx"].metrics[src_glyph][0]
    return write_glyph_path(
        font,
        dst_glyph,
        path,
        advance_width=aw,
        vert_advance=vert_advance,
        vert_origin_y=vert_origin_y,
        simplify_before_write=False,
    )


def translate_glyph_in_place(font: TTFont, glyph_name: str, dx: float, dy: float) -> None:
    """原地平移一个 TrueType 字形（直接改轮廓点，避免重复曲线拟合失真）。"""
    if abs(dx) < 0.5 and abs(dy) < 0.5:
        return
    idx_x = int(round(dx))
    idx_y = int(round(dy))
    if idx_x == 0 and idx_y == 0:
        return
    glyf = font["glyf"]
    g = glyf[glyph_name]
    if g.isComposite():
        for comp in g.components:
            cx, cy = getattr(comp, "x", 0), getattr(comp, "y", 0)
            comp.x = cx + idx_x
            comp.y = cy + idx_y
    elif g.numberOfContours > 0:
        g.coordinates.translate((idx_x, idx_y))
    g.recalcBounds(glyf)
    aw, _ = font["hmtx"].metrics[glyph_name]
    lsb = int(round(g.xMin)) if g.numberOfContours != 0 else 0
    font["hmtx"].metrics[glyph_name] = (aw, lsb)


def add_cmap_mapping(font: TTFont, codepoint: int, glyph_name: str) -> None:
    """将 Unicode 码位写入 cmap（兼容 BMP format 4 与全平面 format 12）。"""
    cmap_tbl = font["cmap"]
    has_fmt12 = False
    for sub in cmap_tbl.tables:
        if not sub.isUnicode():
            continue
        if sub.format == 4 and codepoint <= 0xFFFF:
            sub.cmap[codepoint] = glyph_name
        elif sub.format == 12:
            sub.cmap[codepoint] = glyph_name
            has_fmt12 = True
    if codepoint > 0xFFFF and not has_fmt12:
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

        base_map = dict(font.getBestCmap() or {})
        base_map[codepoint] = glyph_name
        sub12 = CmapSubtable.newSubtable(12)
        sub12.platformID = 3
        sub12.platEncID = 10
        sub12.language = 0
        sub12.cmap = base_map
        cmap_tbl.tables.append(sub12)


def get_ink_projection(
    path: pathops.Path,
    axis: str = "x",
    bins: int = 200,
    span: tuple[float, float] = (0.0, 1000.0),
) -> list[float]:
    """
    通过采样轮廓曲线段计算 x 或 y 方向墨迹投影密度（供拼字偏旁分界线查找使用）。
    """
    lo, hi = span
    if hi <= lo or bins <= 0:
        return [0.0] * max(bins, 1)
    hist = [0.0] * bins
    inv = bins / (hi - lo)

    def mark_seg(p0: tuple[float, float], p1: tuple[float, float]) -> None:
        v0 = p0[0] if axis == "x" else p0[1]
        v1 = p1[0] if axis == "x" else p1[1]
        o0 = p0[1] if axis == "x" else p0[0]
        o1 = p1[1] if axis == "x" else p1[0]
        length = math.hypot(v1 - v0, o1 - o0)
        steps = max(2, int(length / 10.0))
        w = length / steps
        for i in range(steps + 1):
            t = i / steps
            val = v0 + (v1 - v0) * t
            b = int((val - lo) * inv)
            if 0 <= b < bins:
                hist[b] += w

    for sub in path.contours:
        cur: tuple[float, float] | None = None
        start: tuple[float, float] | None = None
        for verb, pts in sub:
            if verb == pathops.PathVerb.MOVE:
                cur = pts[0]
                start = pts[0]
            elif verb == pathops.PathVerb.LINE and cur is not None:
                mark_seg(cur, pts[0])
                cur = pts[0]
            elif verb == pathops.PathVerb.QUAD and cur is not None:
                p0, p1, p2 = cur, pts[0], pts[1]
                prev = p0
                for s in range(1, 7):
                    t = s / 6.0
                    mt = 1.0 - t
                    nx = mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0]
                    ny = mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]
                    mark_seg(prev, (nx, ny))
                    prev = (nx, ny)
                cur = p2
            elif verb == pathops.PathVerb.CUBIC and cur is not None:
                p0, p1, p2, p3 = cur, pts[0], pts[1], pts[2]
                prev = p0
                for s in range(1, 9):
                    t = s / 8.0
                    mt = 1.0 - t
                    nx = (
                        mt**3 * p0[0]
                        + 3 * mt**2 * t * p1[0]
                        + 3 * mt * t**2 * p2[0]
                        + t**3 * p3[0]
                    )
                    ny = (
                        mt**3 * p0[1]
                        + 3 * mt**2 * t * p1[1]
                        + 3 * mt * t**2 * p2[1]
                        + t**3 * p3[1]
                    )
                    mark_seg(prev, (nx, ny))
                    prev = (nx, ny)
                cur = p3
            elif verb == pathops.PathVerb.CLOSE and cur is not None and start is not None:
                mark_seg(cur, start)
                cur = start
    return hist


def estimate_stroke_thickness(font: TTFont, glyph_names: Iterable[str]) -> list[float]:
    """
    通过 轮廓总面积 / (总周长 / 2) 估算每个汉字的平均笔画粗细（用于自动识别标准 vs 手写）。
    """
    estimates: list[float] = []
    for gn in glyph_names:
        p = glyph_to_path(font, gn)
        if len(p) == 0:
            continue
        total_area = 0.0
        total_perim = 0.0
        for sub in p.contours:
            total_area += _approx_contour_area(sub)
            cur = None
            start = None
            for verb, pts in sub:
                if verb == pathops.PathVerb.MOVE:
                    cur = pts[0]
                    start = pts[0]
                elif verb in (pathops.PathVerb.LINE, pathops.PathVerb.QUAD, pathops.PathVerb.CUBIC) and cur is not None:
                    end = pts[-1]
                    total_perim += math.hypot(end[0] - cur[0], end[1] - cur[1])
                    cur = end
                elif verb == pathops.PathVerb.CLOSE and cur is not None and start is not None:
                    total_perim += math.hypot(start[0] - cur[0], start[1] - cur[1])
                    cur = start
        if total_perim > 50.0 and abs(total_area) > 100.0:
            thickness = abs(total_area) / (total_perim * 0.5)
            estimates.append(thickness)
    return estimates
