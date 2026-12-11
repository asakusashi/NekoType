"""
导出自检与底线校验模块（verify）
保证 NekoType 对原字体的修改严格限定在白名单范围内：
- 原有字形索引、轮廓、hmtx、vmtx 完全未改动
- GSUB / GPOS / OS/2 / fpgm / prep / cvt  / gasp / kern 二进制完全未改动
- vhea / hhea 除 numberOf*Metrics 外完全未改动
- head.modified 未改动；改名关闭时 name 表和 head.fontRevision 未改动
- cmap 原有码位与 IVS（format 14）未改动
- hdmx / LTSH 保留并补齐新字形
- 新增字形坐标全整数且 TrueType 外轮廓为顺时针（AreaPen < 0）
- SFNT 整文件校验和为 0xb1b0afba
"""

from __future__ import annotations

import io
import struct
from typing import Any

from fontTools.pens.areaPen import AreaPen
from fontTools.ttLib import TTFont

PROTECTED_BINARY_TABLES = (
    "GSUB",
    "GPOS",
    "OS/2",
    "fpgm",
    "prep",
    "cvt ",
    "gasp",
    "kern",
)

EXPECTED_SFNT_CHECKSUM = 0xB1B0AFBA


def verify_sfnt_checksum(font_bytes: bytes) -> tuple[bool, int]:
    """计算 SFNT 整文件 32-bit 校验和，标准值应为 0xb1b0afba。"""
    pad_len = (-len(font_bytes)) % 4
    padded = font_bytes + (b"\x00" * pad_len)
    total = 0
    for (val,) in struct.iter_unpack(">I", padded):
        total = (total + val) & 0xFFFFFFFF
    return (total == EXPECTED_SFNT_CHECKSUM, total)


def _glyph_signature(font: TTFont, gname: str) -> Any:
    """提取 TrueType 字形的结构签名，用于精确比对原有字形是否未被改动。"""
    glyf = font["glyf"]
    g = glyf[gname]
    n_contours = int(g.numberOfContours)
    if n_contours == 0:
        return ("empty",)
    if g.isComposite():
        comps = tuple(
            (
                c.glyphName,
                getattr(c, "x", None),
                getattr(c, "y", None),
                getattr(c, "transform", None),
                getattr(c, "firstPt", None),
                getattr(c, "secondPt", None),
                c.flags,
            )
            for c in g.components
        )
        return (
            "composite",
            comps,
            getattr(g, "xMin", 0),
            getattr(g, "yMin", 0),
            getattr(g, "xMax", 0),
            getattr(g, "yMax", 0),
            getattr(g, "program", None).getBytecode() if getattr(g, "program", None) else b"",
        )
    return (
        "simple",
        n_contours,
        tuple(g.endPtsOfContours),
        tuple(tuple(pt) for pt in g.coordinates),
        tuple(g.flags),
        getattr(g, "xMin", 0),
        getattr(g, "yMin", 0),
        getattr(g, "xMax", 0),
        getattr(g, "yMax", 0),
        getattr(g, "program", None).getBytecode() if getattr(g, "program", None) else b"",
    )


def _header_fields_except(tbl: Any, exclude: set[str]) -> dict[str, Any]:
    return {
        k: v
        for k, v in vars(tbl).items()
        if k not in exclude and not k.startswith("_")
    }


def _check_glyph_geometry_integer_and_clockwise(font: TTFont, gname: str) -> list[str]:
    errs: list[str] = []
    glyf = font["glyf"]
    g = glyf[gname]
    if g.numberOfContours > 0:
        for x, y in g.coordinates:
            if not (isinstance(x, int) and isinstance(y, int)):
                errs.append(f"新增字形 {gname} 存在非整数坐标 ({x}, {y})")
                break
        gs = font.getGlyphSet()
        apen = AreaPen(gs)
        gs[gname].draw(apen)
        if apen.value >= 0:
            errs.append(f"新增字形 {gname} 轮廓方向异常（AreaPen={apen.value:.1f}，TrueType 外轮廓应 < 0）")
    return errs


def verify_untouched(
    orig_bytes: bytes,
    new_bytes: bytes,
    added_glyphs: list[str] | None = None,
    rename_enabled: bool = False,
    replaced_codepoints: set[int] | None = None,
) -> dict[str, Any]:
    """
    比对原字体与导出字体，确认所有修改严格处于白名单内。
    返回 {"ok": bool, "errors": list[str], "summary": dict}。
    """
    errors: list[str] = []
    replaced = set(replaced_codepoints or set())
    expected_added = list(added_glyphs or [])

    # 1. SFNT 整文件校验和
    cs_ok, cs_val = verify_sfnt_checksum(new_bytes)
    if not cs_ok:
        errors.append(f"SFNT 整文件校验和错误：0x{cs_val:08x}（应为 0xb1b0afba）")

    orig = TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
    new = TTFont(io.BytesIO(new_bytes), recalcTimestamp=False, recalcBBoxes=False)

    if "glyf" not in orig or "glyf" not in new:
        errors.append("缺少 glyf 表（仅支持 TrueType 轮廓字体）")
        return {"ok": False, "errors": errors, "summary": {}}

    # 2. glyphOrder 与 maxp.numGlyphs
    orig_order = list(orig.getGlyphOrder())
    new_order = list(new.getGlyphOrder())
    n_orig = len(orig_order)
    is_post3 = ("post" in orig and float(orig["post"].formatType) == 3.0)

    if len(new_order) < n_orig:
        errors.append("glyphOrder 长度变小：原有字形被删除")
    elif not is_post3 and new_order[:n_orig] != orig_order:
        errors.append("glyphOrder 前缀被改变：原有字形索引发生错位或被删除")
    elif is_post3 and len(new_order) != n_orig + len(expected_added):
        errors.append(
            f"post 3.0 字形数量不符：原 {n_orig} + 新增 {len(expected_added)} != 实际 {len(new_order)}"
        )

    actual_added = new_order[n_orig:]
    if expected_added and not is_post3 and actual_added != expected_added:
        errors.append(f"新增字形顺序不符：期望 {expected_added}，实际 {actual_added}")

    if int(new["maxp"].numGlyphs) != len(new_order):
        errors.append(
            f"maxp.numGlyphs ({new['maxp'].numGlyphs}) 与 glyphOrder 长度 ({len(new_order)}) 不一致"
        )

    # 3. 原有字形轮廓、hmtx、vmtx
    orig_hmtx = orig["hmtx"].metrics
    new_hmtx = new["hmtx"].metrics
    orig_vmtx = orig["vmtx"].metrics if "vmtx" in orig else None
    new_vmtx = new["vmtx"].metrics if "vmtx" in new else None

    if (orig_vmtx is not None) != (new_vmtx is not None):
        errors.append("vmtx 表的存在性发生了变化")

    changed_glyf: list[str] = []
    changed_hmtx: list[str] = []
    changed_vmtx: list[str] = []
    for gn in orig_order:
        if gn not in new["glyf"]:
            changed_glyf.append(gn)
            continue
        if _glyph_signature(orig, gn) != _glyph_signature(new, gn):
            changed_glyf.append(gn)
        if orig_hmtx.get(gn) != new_hmtx.get(gn):
            changed_hmtx.append(gn)
        if orig_vmtx is not None and new_vmtx is not None:
            if orig_vmtx.get(gn) != new_vmtx.get(gn):
                changed_vmtx.append(gn)

    if changed_glyf:
        errors.append(f"原有字形轮廓被修改（共 {len(changed_glyf)} 个，示例：{changed_glyf[:5]}）")
    if changed_hmtx:
        errors.append(f"原有字形 hmtx 度量被修改（共 {len(changed_hmtx)} 个，示例：{changed_hmtx[:5]}）")
    if changed_vmtx:
        errors.append(f"原有字形 vmtx 度量被修改（共 {len(changed_vmtx)} 个，示例：{changed_vmtx[:5]}）")

    # 4. 受保护表的二进制比对
    for tag in PROTECTED_BINARY_TABLES:
        in_orig = tag in orig
        in_new = tag in new
        if in_orig != in_new:
            errors.append(f"受保护表 {tag} 存在性变化（orig={in_orig}, new={in_new}）")
            continue
        if in_orig and orig.getTableData(tag) != new.getTableData(tag):
            errors.append(f"受保护表 {tag} 二进制内容被修改")

    # 5. hhea / vhea 除 numberOf*Metrics 外的字段
    if "hhea" in orig and "hhea" in new:
        h_orig = _header_fields_except(orig["hhea"], {"numberOfHMetrics", "tableTag"})
        h_new = _header_fields_except(new["hhea"], {"numberOfHMetrics", "tableTag"})
        if h_orig != h_new:
            errors.append("hhea 表除 numberOfHMetrics 外的字段被修改")
    if ("vhea" in orig) != ("vhea" in new):
        errors.append("vhea 表的存在性发生了变化")
    elif "vhea" in orig and "vhea" in new:
        v_orig = _header_fields_except(orig["vhea"], {"numberOfVMetrics", "tableTag"})
        v_new = _header_fields_except(new["vhea"], {"numberOfVMetrics", "tableTag"})
        if v_orig != v_new:
            errors.append("vhea 表除 numberOfVMetrics 外的字段被修改")

    # 6. head 时间戳与（未改名时）fontRevision / name 表
    if orig["head"].modified != new["head"].modified:
        errors.append(f"head.modified 被修改（{orig['head'].modified} -> {new['head'].modified}）")
    if orig["head"].created != new["head"].created:
        errors.append("head.created 被修改")

    if not rename_enabled:
        if orig.getTableData("name") != new.getTableData("name"):
            errors.append("未开启改名开关，但 name 表被修改")
        if orig["head"].fontRevision != new["head"].fontRevision:
            errors.append(
                f"未开启改名开关，但 head.fontRevision 被修改（{orig['head'].fontRevision} -> {new['head'].fontRevision}）"
            )

    # 7. post 格式保留检查
    if "post" in orig and "post" in new:
        orig_fmt = float(orig["post"].formatType)
        new_fmt = float(new["post"].formatType)
        if orig_fmt == 3.0 and new_fmt != 3.0:
            errors.append(f"post 3.0 格式被篡改为 {new_fmt}")
        elif orig_fmt == 2.0 and new_fmt != 2.0:
            errors.append(f"post 2.0 格式被篡改为 {new_fmt}")

    # 8. cmap 原有码位与 IVS（format 14）
    orig_best = orig.getBestCmap() or {}
    new_best = new.getBestCmap() or {}
    changed_cmap: list[str] = []
    for cp, gn in orig_best.items():
        if cp in replaced:
            continue
        if new_best.get(cp) != gn:
            changed_cmap.append(f"U+{cp:04X}")
    if changed_cmap:
        errors.append(f"cmap 原有码位映射被修改（共 {len(changed_cmap)} 个，示例：{changed_cmap[:5]}）")

    orig_ivs = [t for t in orig["cmap"].tables if t.format == 14]
    new_ivs = [t for t in new["cmap"].tables if t.format == 14]
    if len(orig_ivs) != len(new_ivs):
        errors.append("IVS（cmap format 14）子表数量变化")
    else:
        for t1, t2 in zip(orig_ivs, new_ivs):
            if t1.uvsDict != t2.uvsDict:
                errors.append("IVS（cmap format 14）条目内容或数量被修改")

    # 9. hdmx / LTSH
    if "hdmx" in orig:
        if "hdmx" not in new:
            errors.append("原字体存在 hdmx 表，但新字体缺失")
        else:
            o_hdmx = orig["hdmx"].hdmx
            n_hdmx = new["hdmx"].hdmx
            if sorted(o_hdmx.keys()) != sorted(n_hdmx.keys()):
                errors.append("hdmx ppem 列表发生变化")
            else:
                for ppem, o_widths in o_hdmx.items():
                    n_widths = n_hdmx[ppem]
                    for gn in orig_order:
                        if o_widths.get(gn) != n_widths.get(gn):
                            errors.append(f"hdmx[{ppem}] 原有字形 {gn} 宽度被修改")
                            break
                    for gn in actual_added:
                        if gn not in n_widths:
                            errors.append(f"hdmx[{ppem}] 缺少新增字形 {gn} 的宽度条目")
                            break

    if "LTSH" in orig:
        if "LTSH" not in new:
            errors.append("原字体存在 LTSH 表，但新字体缺失")
        else:
            o_yp = orig["LTSH"].yPels
            n_yp = new["LTSH"].yPels
            for gn in orig_order:
                if o_yp.get(gn) != n_yp.get(gn):
                    errors.append(f"LTSH 原有字形 {gn} yPel 被修改")
                    break
            for gn in actual_added:
                if gn not in n_yp:
                    errors.append(f"LTSH 缺少新增字形 {gn} 的 yPel 条目")
                    break

    # 10. 新增字形轮廓检查
    for gn in actual_added:
        errors.extend(_check_glyph_geometry_integer_and_clockwise(new, gn))

    summary = {
        "orig_glyph_count": n_orig,
        "new_glyph_count": len(new_order),
        "added_glyphs": actual_added,
        "sfnt_checksum": f"0x{cs_val:08x}",
        "sfnt_checksum_ok": cs_ok,
        "rename_enabled": rename_enabled,
        "has_vmtx": orig_vmtx is not None,
        "has_hdmx": "hdmx" in orig,
        "has_ltsh": "LTSH" in orig,
        "ivs_entries": sum(sum(len(v) for v in t.uvsDict.values()) for t in orig_ivs),
    }
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "summary": summary,
    }
