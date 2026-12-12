"""
共享无状态 SFNT 结构校验与整库差异对比函数（sfnt_check）
供拼字台 verify.py 与修字台 verify.py 共用。
"""

from __future__ import annotations

import io
import struct
from typing import Any

from fontTools.misc.psCharStrings import T2WidthExtractor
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

# SFNT 中随其他表/字形变化会自动重算的被动表/字段
PASSIVE_TABLES = {"head", "loca", "maxp", "post"}


def verify_sfnt_checksum(font_bytes: bytes) -> tuple[bool, int]:
    """计算 SFNT 整文件 32-bit 校验和，标准值应为 0xb1b0afba。"""
    pad_len = (-len(font_bytes)) % 4
    padded = font_bytes + (b"\x00" * pad_len)
    total = 0
    for (val,) in struct.iter_unpack(">I", padded):
        total = (total + val) & 0xFFFFFFFF
    return (total == EXPECTED_SFNT_CHECKSUM, total)


def glyph_signature(font: TTFont, gname: str) -> Any:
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


def header_fields_except(tbl: Any, exclude: set[str]) -> dict[str, Any]:
    return {
        k: v
        for k, v in vars(tbl).items()
        if k not in exclude and not k.startswith("_")
    }


def check_new_glyph_outline(font: TTFont, gname: str) -> list[str]:
    """检查单个新增/生成字形的轮廓绕向（TTF < 0，CFF > 0）、整数坐标及 CFF 宽度一致。"""
    errs: list[str] = []
    if "CFF " in font and "glyf" not in font:
        gs = font.getGlyphSet()
        apen = AreaPen(gs)
        gs[gname].draw(apen)
        if apen.value != 0 and apen.value <= 0:
            errs.append(f"新增 OTF 字形 {gname} 轮廓方向异常（AreaPen={apen.value:.1f}，CFF 外轮廓应 > 0）")
        cff = font["CFF "].cff
        top = cff.topDictIndex[0]
        cs = top.CharStrings[gname]
        if hasattr(top, "ROS"):
            gid = font.getGlyphID(gname)
            priv = top.FDArray[int(top.FDSelect[gid])].Private
        else:
            priv = top.Private
        ext = T2WidthExtractor(
            getattr(priv, "Subrs", []),
            cff.GlobalSubrs,
            getattr(priv, "nominalWidthX", 0),
            getattr(priv, "defaultWidthX", 0),
        )
        ext.execute(cs)
        t2_w = getattr(ext, "width", None)
        hmtx_w = font["hmtx"].metrics[gname][0]
        if t2_w is None or int(round(t2_w)) != int(hmtx_w):
            errs.append(f"新增 OTF 字形 {gname} CharString 宽度 ({t2_w}) 与 hmtx ({hmtx_w}) 不一致")
        return errs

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


def _parse_loca_offsets(loca_bytes: bytes, index_to_loc_format: int, num_glyphs: int) -> list[int] | None:
    """按 head.indexToLocFormat 直接从 loca 原始字节解析偏移表，避免反编译整个 glyf 表。"""
    need = num_glyphs + 1
    if index_to_loc_format == 0:
        if len(loca_bytes) < need * 2:
            return None
        return [v * 2 for (v,) in struct.iter_unpack(">H", loca_bytes[: need * 2])]
    if index_to_loc_format == 1:
        if len(loca_bytes) < need * 4:
            return None
        return [v for (v,) in struct.iter_unpack(">I", loca_bytes[: need * 4])]
    return None


def diff_fonts(
    orig_bytes: bytes,
    new_bytes: bytes,
    orig_font: TTFont | None = None,
    new_font: TTFont | None = None,
) -> dict[str, Any]:
    """
    对比原字体与新字体，生成结构化的「实际改动集合」（先比表字节，再按 GID 字节切片，按需解码）：
    - added_tables / removed_tables / changed_tables
    - added_glyphs / added_gids / modified_glyphs
    - changed_hmtx / changed_vmtx / changed_tsb / changed_vadv
    - changed_hhea_fields / changed_vhea_fields / changed_os2_fields / changed_head_fields
    - changed_cmap_cps / sfnt_checksum_ok
    """
    orig = orig_font if orig_font is not None else TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
    new = new_font if new_font is not None else TTFont(io.BytesIO(new_bytes), recalcTimestamp=False, recalcBBoxes=False)

    orig_tags = set(orig.keys()) - {"GlyphOrder"}
    new_tags = set(new.keys()) - {"GlyphOrder"}
    added_tables = sorted(new_tags - orig_tags)
    removed_tables = sorted(orig_tags - new_tags)
    common_tables = sorted(orig_tags & new_tags)

    changed_tables: list[str] = []
    changed_set: set[str] = set()
    for tag in common_tables:
        if orig.getTableData(tag) != new.getTableData(tag):
            changed_tables.append(tag)
            changed_set.add(tag)

    orig_order = list(orig.getGlyphOrder())
    new_order = list(new.getGlyphOrder())
    orig_count = len(orig_order)
    new_count = len(new_order)
    added_gids = list(range(orig_count, new_count)) if new_count > orig_count else []
    added_glyphs = [new_order[g] for g in added_gids]

    # 1. 原轮廓对比（先比整表字节；有变化时对 TTF 按 loca 切片对比，只解码字节不同的字形）
    modified_glyphs: list[str] = []
    if "glyf" in orig and "glyf" in new and "glyf" in changed_set:
        orig_glyf_bytes = orig.getTableData("glyf")
        new_glyf_bytes = new.getTableData("glyf")
        orig_loca = (
            _parse_loca_offsets(orig.getTableData("loca"), int(orig["head"].indexToLocFormat), orig_count)
            if "loca" in orig
            else None
        )
        new_loca = (
            _parse_loca_offsets(new.getTableData("loca"), int(new["head"].indexToLocFormat), new_count)
            if "loca" in new
            else None
        )
        for gid in range(orig_count):
            o_gn = orig_order[gid]
            n_gn = new_order[gid] if gid < new_count else None
            if n_gn is None:
                modified_glyphs.append(o_gn)
                continue
            if orig_loca is not None and new_loca is not None:
                o_s, o_e = orig_loca[gid], orig_loca[gid + 1]
                n_s, n_e = new_loca[gid], new_loca[gid + 1]
                if orig_glyf_bytes[o_s:o_e] == new_glyf_bytes[n_s:n_e]:
                    continue
            if n_gn not in new["glyf"] or glyph_signature(orig, o_gn) != glyph_signature(new, n_gn):
                modified_glyphs.append(o_gn)
    elif "CFF " in orig and "CFF " in new and "CFF " in changed_set:
        ocs = orig["CFF "].cff.topDictIndex[0].CharStrings
        ncs = new["CFF "].cff.topDictIndex[0].CharStrings
        for gid in range(orig_count):
            o_gn = orig_order[gid]
            n_gn = new_order[gid] if gid < new_count else None
            if n_gn is None or n_gn not in ncs:
                modified_glyphs.append(o_gn)
                continue
            ob = getattr(ocs[o_gn], "bytecode", None)
            nb = getattr(ncs[n_gn], "bytecode", None)
            if ob is not None and nb is not None:
                if ob != nb:
                    modified_glyphs.append(o_gn)
            elif ocs[o_gn].program != ncs[n_gn].program:
                modified_glyphs.append(o_gn)

    # 2. hmtx 对比（仅 hmtx 表有变化时执行，按 GID 对齐）
    changed_hmtx: list[str] = []
    if "hmtx" in changed_set:
        o_hmtx = orig["hmtx"].metrics
        n_hmtx = new["hmtx"].metrics
        for gid in range(orig_count):
            o_gn = orig_order[gid]
            n_gn = new_order[gid] if gid < new_count else None
            if n_gn is None or o_hmtx.get(o_gn) != n_hmtx.get(n_gn):
                changed_hmtx.append(o_gn)

    # 3. vmtx 对比（仅 vmtx 表均有且有变化时执行，按 GID 对齐）
    changed_vmtx: list[str] = []
    changed_tsb: list[str] = []
    changed_vadv: list[str] = []
    if "vmtx" in orig and "vmtx" in new and "vmtx" in changed_set:
        o_vm = orig["vmtx"].metrics
        n_vm = new["vmtx"].metrics
        for gid in range(orig_count):
            o_gn = orig_order[gid]
            n_gn = new_order[gid] if gid < new_count else None
            ov = o_vm.get(o_gn)
            nv = n_vm.get(n_gn) if n_gn is not None else None
            if ov != nv:
                changed_vmtx.append(o_gn)
                if ov and nv:
                    if ov[0] != nv[0]:
                        changed_vadv.append(o_gn)
                    if ov[1] != nv[1]:
                        changed_tsb.append(o_gn)

    def _normalize_field_val(val: Any) -> Any:
        if hasattr(val, "__dict__") and not isinstance(val, (bytes, bytearray, str, int, float, bool)):
            return tuple(sorted((k, _normalize_field_val(v)) for k, v in vars(val).items() if not k.startswith("_")))
        return val

    def _diff_fields(tag: str) -> list[str]:
        if tag not in changed_set or tag not in orig or tag not in new:
            return []
        f1 = header_fields_except(orig[tag], {"tableTag"})
        f2 = header_fields_except(new[tag], {"tableTag"})
        return sorted(
            k for k in (set(f1) | set(f2))
            if _normalize_field_val(f1.get(k)) != _normalize_field_val(f2.get(k))
        )

    changed_hhea_fields = _diff_fields("hhea")
    changed_vhea_fields = _diff_fields("vhea")
    changed_os2_fields = _diff_fields("OS/2")
    changed_head_fields = _diff_fields("head")

    changed_cmap_cps: list[int] = []
    if "cmap" in changed_set or "cmap" in added_tables:
        o_cmap = orig.getBestCmap() or {}
        n_cmap = new.getBestCmap() or {}
        changed_cmap_cps = sorted(
            cp for cp in (set(o_cmap) | set(n_cmap)) if o_cmap.get(cp) != n_cmap.get(cp)
        )

    return {
        "added_tables": added_tables,
        "removed_tables": removed_tables,
        "changed_tables": changed_tables,
        "added_glyphs": added_glyphs,
        "added_gids": added_gids,
        "modified_glyphs": modified_glyphs,
        "changed_hmtx": changed_hmtx,
        "changed_vmtx": changed_vmtx,
        "changed_tsb": changed_tsb,
        "changed_vadv": changed_vadv,
        "changed_hhea_fields": changed_hhea_fields,
        "changed_vhea_fields": changed_vhea_fields,
        "changed_os2_fields": changed_os2_fields,
        "changed_head_fields": changed_head_fields,
        "changed_cmap_cps": changed_cmap_cps,
        "sfnt_checksum_ok": verify_sfnt_checksum(new_bytes)[0],
    }
