"""
底层字形引擎（glyph_ops）
仅保留拼字核心能力：
- 轮廓读取（含复合字形分解）与包围盒计算
- 平移、缩放与 skia-pathops 布尔并集
- 经 RoundingPen 整数化 + AreaPen 顺时针校验的 TrueType 二次贝塞尔写回
- 继承来源字 hmtx / vmtx / hdmx / LTSH，绝不重算原字体全局表
- SVG 路径导出与投影切分辅助
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import pathops
from fontTools.misc.transform import Transform
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.roundingPen import RoundingPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph

BBox = tuple[float, float, float, float]


def is_cff_font(font: TTFont) -> bool:
    """判断是否为静态 CFF（.otf）字体。"""
    return "CFF " in font and "glyf" not in font


def is_cid_cff_font(font: TTFont) -> bool:
    """判断是否为 CID-keyed CFF（常见于日文 .otf）字体。"""
    if not is_cff_font(font):
        return False
    top = font["CFF "].cff.topDictIndex[0]
    return hasattr(top, "ROS")


def next_cid_glyph_name(font: TTFont) -> tuple[str, int]:
    """为 CID-keyed CFF 生成下一个递增的 cidXXXXX 字形名。"""
    max_cid = -1
    for gn in font.getGlyphOrder():
        if gn.startswith("cid") and gn[3:].isdigit():
            max_cid = max(max_cid, int(gn[3:]))
    next_cid = max_cid + 1
    return f"cid{next_cid:05d}", next_cid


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
    - index, path, bbox, area, cx, cy, svg_d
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


def rotate_path_rigid(
    path: pathops.Path,
    deg_ccw: float,
    pivot: tuple[float, float] = (0.0, 0.0),
) -> pathops.Path:
    """刚体旋转（行列式 +1，正值为逆时针，-90 为顺时针 90°；严禁切变）。"""
    if abs(deg_ccw) < 1e-5 or len(path) == 0:
        return pathops.Path(path)
    px, py = pivot
    rad = math.radians(deg_ccw)
    t = Transform().translate(px, py).rotate(rad).translate(-px, -py)
    return transform_path(path, t)


def compensate_stroke_x(path: pathops.Path, delta_x: float) -> pathops.Path:
    """水平笔画粗细补偿（左右微移与原轮廓求并集，避免竖笔横向压缩后变细）。"""
    if delta_x <= 0.8 or len(path) == 0:
        return pathops.Path(path)
    half = min(delta_x / 2.0, 22.0)
    left = translate_path(path, -half, 0.0)
    right = translate_path(path, half, 0.0)
    return union_paths([left, path, right], simplify=True)


def simplify_path(
    path: pathops.Path,
    fix_winding: bool = True,
    clockwise: bool = True,
) -> pathops.Path:
    """使用 skia-pathops 简化重叠路径并规范绕向（TTF 外轮廓顺时针，CFF 逆时针）。"""
    if len(path) == 0:
        return pathops.Path()
    try:
        simplified = pathops.simplify(path, clockwise=clockwise, fix_winding=fix_winding)
        if simplified is not None and len(simplified) > 0:
            return simplified
    except pathops.PathOpsError:
        pass
    return pathops.Path(path)


def union_paths(paths: Sequence[pathops.Path], simplify: bool = True) -> pathops.Path:
    """将多个路径做布尔并集（skia-pathops），自动消除重叠区域并规范顺时针外轮廓。"""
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
    merged = pathops.Path()
    pen = merged.getPen()
    for p in non_empty:
        p.draw(pen)
    return merged


def path_to_tt_glyph(path: pathops.Path, max_err: float = 1.0) -> Glyph:
    """
    将 pathops.Path 转回 TrueType 二次贝塞尔 Glyph：
    - 经过 RoundingPen 整数化所有坐标，防止浮点产生退化线段
    - 写入前确保轮廓外向顺时针，写入后用 AreaPen 校验 < 0
    """
    norm_path = simplify_path(path, fix_winding=True) if len(path) > 0 else path
    tt_pen = TTGlyphPen(None)
    if len(norm_path) > 0:
        round_pen = RoundingPen(tt_pen)
        cu2qu_pen = Cu2QuPen(round_pen, max_err=max_err, reverse_direction=False)
        norm_path.draw(cu2qu_pen)
    glyph = tt_pen.glyph(dropImpliedOnCurves=True)
    if glyph.numberOfContours > 0:
        apen = AreaPen(None)
        glyph.draw(apen, None)
        if apen.value >= 0:
            # 极端情形兜底反序后重绘
            rev_path = pathops.Path(norm_path)
            rev_path.reverse()
            tt_pen2 = TTGlyphPen(None)
            round_pen2 = RoundingPen(tt_pen2)
            cu2qu_pen2 = Cu2QuPen(round_pen2, max_err=max_err, reverse_direction=False)
            rev_path.draw(cu2qu_pen2)
            glyph = tt_pen2.glyph(dropImpliedOnCurves=True)
            apen2 = AreaPen(None)
            glyph.draw(apen2, None)
            assert apen2.value < 0, f"TrueType 外轮廓必须为顺时针（AreaPen={apen2.value}）"
    return glyph


def path_to_cff_charstring(
    path: pathops.Path,
    width: float | None,
    private: Any,
    global_subrs: Any,
) -> Any:
    """
    将 pathops.Path 直接转为 CFF Type 2 CharString（保留三次贝塞尔）：
    - 经过 RoundingPen 整数化所有坐标
    - 规范为逆时针外轮廓，写入后用 AreaPen 校验 > 0
    """
    norm_path = simplify_path(path, fix_winding=True, clockwise=False) if len(path) > 0 else path
    t2_pen = T2CharStringPen(width=width, glyphSet=None)
    if len(norm_path) > 0:
        norm_path.draw(RoundingPen(t2_pen))
    cs = t2_pen.getCharString(private=private, globalSubrs=global_subrs)
    if len(norm_path) > 0:
        apen = AreaPen(None)
        cs.draw(apen)
        if apen.value <= 0:
            rev_path = pathops.Path(norm_path)
            rev_path.reverse()
            t2_pen2 = T2CharStringPen(width=width, glyphSet=None)
            rev_path.draw(RoundingPen(t2_pen2))
            cs = t2_pen2.getCharString(private=private, globalSubrs=global_subrs)
            apen2 = AreaPen(None)
            cs.draw(apen2)
            assert apen2.value > 0, f"CFF 外轮廓必须为逆时针（AreaPen={apen2.value}）"
    return cs


def path_to_svg_d(path: pathops.Path, precision: int = 1) -> str:
    """导出 SVG path `d` 字符串（字体 Y 向上坐标，前端用 scale(1,-1) 渲染）。"""
    if len(path) == 0:
        return ""
    fmt = f"%.{precision}f"
    pen = SVGPathPen(None, ntos=lambda v: _fmt_num(v, fmt))
    path.draw(pen)
    return pen.getCommands()


def _fmt_num(v: float, fmt: str) -> str:
    s = fmt % v
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def ensure_writable_post(font: TTFont) -> None:
    """
    确保 post 表支持新增自定义字形名：
    - format 3.0 保持不变
    - format 2.0 保留既有 extraNames 与 mapping，绝不清空
    - 其他旧格式升级为 2.0 并保留已有字段
    """
    if "post" not in font:
        return
    post = font["post"]
    fmt = float(post.formatType)
    if fmt == 3.0:
        return
    if fmt == 2.0:
        if not hasattr(post, "extraNames") or post.extraNames is None:
            post.extraNames = []
        if not hasattr(post, "mapping") or post.mapping is None:
            post.mapping = {}
        return
    post.formatType = 2.0
    post.extraNames = list(getattr(post, "extraNames", []) or [])
    post.mapping = dict(getattr(post, "mapping", {}) or {})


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


def _preload_device_metrics(font: TTFont) -> None:
    """在修改 glyphOrder 前先反编译并转成普通 dict，避免懒加载 _GlyphnamedList 索引错位。"""
    if "hdmx" in font:
        hdmx_tbl = font["hdmx"].hdmx
        for ppem, widths in list(hdmx_tbl.items()):
            if not isinstance(widths, dict):
                hdmx_tbl[ppem] = dict(widths)
    if "LTSH" in font:
        if not isinstance(font["LTSH"].yPels, dict):
            font["LTSH"].yPels = dict(font["LTSH"].yPels)


def _sync_device_metrics(font: TTFont, new_glyph: str, donor_glyph: str | None, fallback_aw: int) -> None:
    """如果原字体含 hdmx / LTSH，为新字形按来源字补齐条目，避免表长不一致或整表丢失。"""
    if "hdmx" in font:
        upem = max(1, int(font["head"].unitsPerEm))
        hdmx_tbl = font["hdmx"].hdmx
        for ppem, widths in list(hdmx_tbl.items()):
            w_dict = widths if isinstance(widths, dict) else dict(widths)
            if donor_glyph and donor_glyph in w_dict:
                w_dict[new_glyph] = int(w_dict[donor_glyph])
            else:
                w_dict[new_glyph] = max(0, min(255, int(round(fallback_aw * ppem / upem))))
            hdmx_tbl[ppem] = w_dict

    if "LTSH" in font:
        y_pels = font["LTSH"].yPels
        if not isinstance(y_pels, dict):
            y_pels = dict(y_pels)
            font["LTSH"].yPels = y_pels
        if donor_glyph and donor_glyph in y_pels:
            y_pels[new_glyph] = int(y_pels[donor_glyph])
        else:
            y_pels[new_glyph] = 1


def write_glyph_path(
    font: TTFont,
    glyph_name: str,
    path: pathops.Path,
    donor_glyph_name: str | None = None,
    max_err: float = 1.0,
    advance_width: int | None = None,
) -> str:
    """
    将拼字路径作为全新字形追加到 glyphOrder 末尾（支持 TTF glyf 与 OTF CFF）：
    - 绝不覆盖已有字形
    - 继承来源字 A 的 hmtx 步进、vmtx 步进及 tsb 公式（new_tsb = donor_tsb + (donor_yMax - new_yMax)）
    - 写入后用 BoundsPen 实测回填 lsb = round(x0) 与新 yMax
    - 同步补齐 hdmx / LTSH / VORG（若有），按需扩展 head 包围盒
    """
    ensure_writable_post(font)
    _preload_device_metrics(font)
    hmtx = font["hmtx"]
    upem = int(font["head"].unitsPerEm)

    donor_bounds = get_glyph_bounds(font, donor_glyph_name) if donor_glyph_name else None
    if advance_width is not None:
        donor_aw = int(advance_width)
    elif donor_glyph_name and donor_glyph_name in hmtx.metrics:
        donor_aw = int(hmtx.metrics[donor_glyph_name][0])
    else:
        donor_aw = upem
    donor_vm = None
    if "vmtx" in font:
        vmtx_metrics = font["vmtx"].metrics
        if donor_glyph_name and donor_glyph_name in vmtx_metrics:
            donor_vm = vmtx_metrics[donor_glyph_name]

    order = list(font.getGlyphOrder())

    if is_cff_font(font):
        cff = font["CFF "].cff
        top = cff.topDictIndex[0]
        is_cid = hasattr(top, "ROS")
        if is_cid:
            glyph_name, new_cid = next_cid_glyph_name(font)
            donor_gid = font.getGlyphID(donor_glyph_name) if (donor_glyph_name and donor_glyph_name in order) else 0
            fd_idx = int(top.FDSelect[donor_gid])
            priv = top.FDArray[fd_idx].Private
        else:
            if glyph_name in order:
                glyph_name = unique_glyph_name(font, glyph_name)
            fd_idx = None
            priv = top.Private

        nom_w = getattr(priv, "nominalWidthX", 0)
        def_w = getattr(priv, "defaultWidthX", 0)
        cs_width = None if donor_aw == def_w else (donor_aw - nom_w)
        cs = path_to_cff_charstring(path, cs_width, priv, cff.GlobalSubrs)

        order.append(glyph_name)
        font.setGlyphOrder(order)
        if glyph_name not in top.charset:
            top.charset.append(glyph_name)
        top.CharStrings.charStringsIndex.append(cs)
        gid = len(top.CharStrings.charStringsIndex.items) - 1
        top.CharStrings.charStrings[glyph_name] = gid
        if is_cid and fd_idx is not None:
            top.FDSelect.gidArray.append(fd_idx)
            if hasattr(top, "CIDCount") and new_cid >= top.CIDCount:
                top.CIDCount = new_cid + 1

        hmtx.metrics[glyph_name] = (donor_aw, 0)
        if "vmtx" in font:
            font["vmtx"].metrics[glyph_name] = (upem, 0)
        if "VORG" in font and donor_glyph_name and donor_glyph_name in font["VORG"].VOriginRecords:
            font["VORG"].VOriginRecords[glyph_name] = font["VORG"].VOriginRecords[donor_glyph_name]
    else:
        glyf = font["glyf"]
        if glyph_name in order or glyph_name in glyf:
            glyph_name = unique_glyph_name(font, glyph_name)

        glyph = path_to_tt_glyph(path, max_err=max_err)

        order.append(glyph_name)
        font.setGlyphOrder(order)
        glyf[glyph_name] = glyph
        glyph.recalcBounds(glyf)
        init_lsb = int(round(glyph.xMin)) if glyph.numberOfContours > 0 else 0
        hmtx.metrics[glyph_name] = (donor_aw, init_lsb)
        if "vmtx" in font:
            font["vmtx"].metrics[glyph_name] = (upem, 0)

    # 写入后用 BoundsPen 实测曲线包围盒并回填精确 lsb / head / vmtx
    measured = get_glyph_bounds(font, glyph_name)
    if measured is not None:
        x0, y0, x1, y1 = measured
        lsb = int(round(x0))
        new_ymax = y1
        head = font["head"]
        head.xMin = min(int(head.xMin), int(math.floor(x0)))
        head.yMin = min(int(head.yMin), int(math.floor(y0)))
        head.xMax = max(int(head.xMax), int(math.ceil(x1)))
        head.yMax = max(int(head.yMax), int(math.ceil(y1)))
    else:
        lsb = 0
        new_ymax = 0.0

    hmtx.metrics[glyph_name] = (donor_aw, lsb)

    if "vmtx" in font:
        vmtx_metrics = font["vmtx"].metrics
        if donor_vm is not None:
            donor_ah, donor_tsb = donor_vm
        else:
            donor_ah, donor_tsb = upem, int(round(0.88 * upem - new_ymax))
        if measured is not None and donor_bounds is not None:
            donor_ymax = donor_bounds[3]
            tsb = int(round(float(donor_tsb) + (float(donor_ymax) - float(new_ymax))))
        elif measured is not None:
            tsb = int(round(donor_tsb))
        else:
            tsb = 0
        vmtx_metrics[glyph_name] = (int(donor_ah), tsb)

    _sync_device_metrics(font, glyph_name, donor_glyph_name, donor_aw)
    font["maxp"].numGlyphs = len(order)
    return glyph_name


def add_cmap_mapping(font: TTFont, codepoint: int, glyph_name: str) -> None:
    """将 Unicode 码位写入 cmap（兼容 BMP format 4 与全平面 format 12，不动 format 14 IVS）。"""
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
    """通过采样轮廓曲线段计算 x 或 y 方向墨迹投影密度（供拼字偏旁分界线查找使用）。"""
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


def glyph_to_svg_d(font: TTFont, glyph_name: str, precision: int = 1) -> str:
    """直接将字体中某字形导出为 SVG path `d` 字符串。"""
    gs = font.getGlyphSet()
    if glyph_name not in gs:
        return ""
    fmt = f"%.{precision}f"
    pen = SVGPathPen(gs, ntos=lambda v: _fmt_num(v, fmt))
    gs[glyph_name].draw(pen)
    return pen.getCommands()


def translate_glyph_in_place(font: TTFont, glyph_name: str, dx: float, dy: float) -> tuple[int, int]:
    """
    原地整数平移一个 TrueType 字形轮廓点（不重新拟合曲线），返回实际平移 (idx_x, idx_y)。
    同时更新 hmtx 的 lsb = round(xMin)；不触碰 vmtx。
    """
    idx_x = int(round(dx))
    idx_y = int(round(dy))
    if idx_x == 0 and idx_y == 0:
        return (0, 0)
    if "glyf" not in font:
        return (0, 0)
    glyf = font["glyf"]
    if glyph_name not in glyf:
        return (0, 0)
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
    return (idx_x, idx_y)


def estimate_stroke_thickness(font: TTFont, glyph_names: Sequence[str]) -> list[float]:
    """通过 轮廓总面积 / (总周长 / 2) 估算每个汉字的平均笔画粗细（用于风格识别）。"""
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
            estimates.append(abs(total_area) / (total_perim * 0.5))
    return estimates
