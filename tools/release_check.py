#!/usr/bin/env python3
"""
NekoType 发版与导出验收脚本（tools/release_check.py）
覆盖规范第七节全部 6 项检查 + verify_untouched 底线自检：
  1. 二进制：SFNT 校验和 0xb1b0afba、maxp.numGlyphs、改名时版本字段一致性
  2. 轮廓：新增字形 AreaPen < 0、整数坐标、字身框范围检查
  3. 消毒与规范：ots-sanitize 与 fontbakery check-opentype -l FAIL
  4. 全库光栅化：freetype-py 逐字光栅化 0 错误
  5. 排版回归（原字体对照）：uharfbuzz 在 ltr/ttb 与各特性开关下 GID 与位置 100% 一致
  6. 系统识别与哈希：macOS CoreText 读取 Family/Style/PS 名 + 字节数与 SHA-256
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import io
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from fontTools.misc.psCharStrings import T2WidthExtractor
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nekotype.shared.sfnt_check import verify_sfnt_checksum
from nekotype.stitch.verify import verify_untouched

REGRESSION_TEXT = "—— 〜〜 ～～ …… ！？ ！！ ？！ ！！！「测试排版」"
REGRESSION_FEATURE_SETS: list[dict[str, bool]] = [
    {},
    {"dlig": True, "salt": True, "ss01": True},
    {"dlig": False, "salt": False, "ss01": False},
    {"vert": True, "vpal": True, "vhal": True},
]


def _check_rename_fields(new_font: TTFont) -> list[str]:
    errs: list[str] = []
    name_tbl = new_font["name"]
    rev = float(new_font["head"].fontRevision)
    rev_str = f"{rev:.3f}"

    # 1. 不得保留日文记录 1041 (0x0411)
    jp_recs = [r for r in name_tbl.names if r.langID == 0x0411]
    if jp_recs:
        errs.append(f"name 表仍包含 {len(jp_recs)} 条日文记录 (langID=1041)")

    # 2. Windows 3/1/1033 与 Mac 1/0/0 必须存在
    for plat, enc, lang, label in ((3, 1, 0x0409, "Win 3/1/1033"), (1, 0, 0, "Mac 1/0/0")):
        for nid in (1, 2, 3, 4, 5, 6):
            if name_tbl.getName(nid, plat, enc, lang) is None:
                errs.append(f"name 表缺少 {label} 的 ID {nid}")

    # 3. PostScript 名 (ID 6) 纯 ASCII 且 <= 29 字符
    for r in name_tbl.names:
        if r.nameID == 6:
            try:
                val = r.toUnicode()
            except Exception:
                errs.append("name ID 6 解码失败")
                continue
            if not re.fullmatch(r"[A-Za-z0-9-]+", val):
                errs.append(f"PostScript 名含非法字符: {val!r}")
            if len(val) > 29:
                errs.append(f"PostScript 名超过 29 字符 ({len(val)}): {val!r}")

    # 4. 标准 RBIBI 字重不写 ID 16/17
    sub_rec = name_tbl.getName(2, 3, 1, 0x0409)
    sub = sub_rec.toUnicode() if sub_rec else "Regular"
    if sub in ("Regular", "Italic", "Bold", "Bold Italic"):
        if name_tbl.getName(16, 3, 1, 0x0409) or name_tbl.getName(17, 3, 1, 0x0409):
            errs.append(f"标准 RBIBI 字重 ({sub}) 不应写入 ID 16/17")

    # 5. 版本号四处同步（head.fontRevision, ID 3, ID 5）
    for plat, enc, lang, label in ((3, 1, 0x0409, "Win 3/1/1033"), (1, 0, 0, "Mac 1/0/0")):
        r5 = name_tbl.getName(5, plat, enc, lang)
        r3 = name_tbl.getName(3, plat, enc, lang)
        if r5 and rev_str not in r5.toUnicode():
            errs.append(f"{label} ID 5 ({r5.toUnicode()}) 未同步 fontRevision ({rev_str})")
        if r3 and rev_str not in r3.toUnicode():
            errs.append(f"{label} ID 3 ({r3.toUnicode()}) 未同步 fontRevision ({rev_str})")

    return errs


def _check_outlines(orig_font: TTFont, new_font: TTFont, added_glyphs: list[str]) -> tuple[str, list[str]]:
    errs: list[str] = []
    upem = float(new_font["head"].unitsPerEm)
    em_top = 0.88 * upem
    em_bottom = em_top - upem

    # 允许沿用原字体已有汉字的极端边界与标准字身框的并集，防止原字体本身出框引发误报
    o_head = orig_font["head"]
    allowed_x0 = min(0.0, float(o_head.xMin))
    allowed_x1 = max(upem, float(o_head.xMax))
    allowed_y0 = min(em_bottom, float(o_head.yMin))
    allowed_y1 = max(em_top, float(o_head.yMax))

    gs = new_font.getGlyphSet()
    is_otf = "CFF " in new_font and "glyf" not in new_font

    if is_otf:
        cff = new_font["CFF "].cff
        top = cff.topDictIndex[0]
        is_cid = hasattr(top, "ROS")
        for gn in added_glyphs:
            apen = AreaPen(gs)
            gs[gn].draw(apen)
            if apen.value != 0 and apen.value <= 0:
                errs.append(f"{gn}: AreaPen={apen.value:.1f} <= 0（CFF 外轮廓应为逆时针 > 0）")
            if is_cid:
                priv = top.FDArray[int(top.FDSelect[new_font.getGlyphID(gn)])].Private
            else:
                priv = top.Private
            ext = T2WidthExtractor(
                getattr(priv, "Subrs", []),
                cff.GlobalSubrs,
                getattr(priv, "nominalWidthX", 0),
                getattr(priv, "defaultWidthX", 0),
            )
            ext.execute(top.CharStrings[gn])
            t2_w = getattr(ext, "width", None)
            hmtx_w = new_font["hmtx"].metrics[gn][0]
            if t2_w is None or int(round(t2_w)) != int(hmtx_w):
                errs.append(f"{gn}: T2Width ({t2_w}) != hmtx ({hmtx_w})")
            bp = BoundsPen(gs)
            gs[gn].draw(bp)
            if bp.bounds:
                x0, y0, x1, y1 = bp.bounds
                if x0 < allowed_x0 - 2 or x1 > allowed_x1 + 2 or y0 < allowed_y0 - 2 or y1 > allowed_y1 + 2:
                    errs.append(
                        f"{gn}: 包围盒 {(x0, y0, x1, y1)} 超出允许字身框 [{allowed_x0}, {allowed_y0}, {allowed_x1}, {allowed_y1}]"
                    )
    else:
        glyf = new_font["glyf"]
        for gn in added_glyphs:
            g = glyf[gn]
            if g.numberOfContours > 0:
                for x, y in g.coordinates:
                    if not (isinstance(x, int) and isinstance(y, int)):
                        errs.append(f"{gn}: 非整数坐标 ({x}, {y})")
                        break
                apen = AreaPen(gs)
                gs[gn].draw(apen)
                if apen.value >= 0:
                    errs.append(f"{gn}: AreaPen={apen.value:.1f} >= 0（非顺时针外轮廓）")
                bp = BoundsPen(gs)
                gs[gn].draw(bp)
                if bp.bounds:
                    x0, y0, x1, y1 = bp.bounds
                    if x0 < allowed_x0 - 2 or x1 > allowed_x1 + 2 or y0 < allowed_y0 - 2 or y1 > allowed_y1 + 2:
                        errs.append(
                            f"{gn}: 包围盒 {(x0, y0, x1, y1)} 超出允许字身框 [{allowed_x0}, {allowed_y0}, {allowed_x1}, {allowed_y1}]"
                        )
    status = "PASS" if not errs else "FAIL"
    return status, errs


def _check_ots_and_fontbakery(new_path: Path, strict: bool) -> list[tuple[str, str, str]]:
    results: list[tuple[str, str, str]] = []

    ots = shutil.which("ots-sanitize")
    if ots:
        proc = subprocess.run([ots, str(new_path)], capture_output=True, text=True)
        if proc.returncode == 0:
            results.append(("ots-sanitize", "PASS", "返回码 0"))
        else:
            results.append(("ots-sanitize", "FAIL", proc.stderr.strip() or proc.stdout.strip() or f"rc={proc.returncode}"))
    else:
        results.append(("ots-sanitize", "FAIL" if strict else "SKIP", "未安装 ots-sanitize"))

    fb = shutil.which("fontbakery")
    if fb:
        proc = subprocess.run(
            [fb, "check-opentype", "-l", "FAIL", str(new_path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            results.append(("fontbakery", "PASS", "0 FAIL / 0 ERROR"))
        else:
            tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-8:]
            results.append(("fontbakery", "FAIL", " | ".join(tail)))
    else:
        results.append(("fontbakery", "FAIL" if strict else "SKIP", "未安装 fontbakery"))

    return results


def _check_freetype_rasterize(new_bytes: bytes, strict: bool) -> tuple[str, str]:
    try:
        import freetype  # type: ignore
    except ImportError:
        return ("FAIL" if strict else "SKIP", "未安装 freetype-py")

    face = freetype.Face(io.BytesIO(new_bytes))
    face.set_char_size(48 * 64)
    total = face.num_glyphs
    failed: list[int] = []
    for gid in range(total):
        try:
            face.load_glyph(gid, freetype.FT_LOAD_RENDER)
        except Exception:
            failed.append(gid)
            if len(failed) >= 5:
                break
    if failed:
        return ("FAIL", f"光栅化失败 GID 示例: {failed}")
    return ("PASS", f"全库 {total} 个字形光栅化 0 错误")


def _shape_sequence(hb_mod: Any, font_bytes: bytes, text: str, direction: str, features: dict[str, bool]) -> list[tuple[int, tuple[int, int, int, int]]]:
    blob = hb_mod.Blob(font_bytes)
    face = hb_mod.Face(blob)
    hb_font = hb_mod.Font(face)
    buf = hb_mod.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    buf.direction = direction
    hb_mod.shape(hb_font, buf, features)
    infos = buf.glyph_infos
    poss = buf.glyph_positions
    return [
        (info.codepoint, (pos.x_advance, pos.y_advance, pos.x_offset, pos.y_offset))
        for info, pos in zip(infos, poss)
    ]


def _check_harfbuzz_regression(
    orig_bytes: bytes,
    new_bytes: bytes,
    stitched_chars: list[str],
    strict: bool,
) -> tuple[str, str]:
    try:
        import uharfbuzz as hb
    except ImportError:
        return ("FAIL" if strict else "SKIP", "未安装 uharfbuzz")

    for direction in ("ltr", "ttb"):
        for feats in REGRESSION_FEATURE_SETS:
            seq_orig = _shape_sequence(hb, orig_bytes, REGRESSION_TEXT, direction, feats)
            seq_new = _shape_sequence(hb, new_bytes, REGRESSION_TEXT, direction, feats)
            if seq_orig != seq_new:
                return (
                    "FAIL",
                    f"排版回归不一致（direction={direction}, features={feats}）",
                )

    # 验证新增字形可以被正确映射且 GID != 0
    if stitched_chars:
        blob = hb.Blob(new_bytes)
        face = hb.Face(blob)
        hb_font = hb.Font(face)
        for ch in stitched_chars:
            buf = hb.Buffer()
            buf.add_str(ch)
            buf.guess_segment_properties()
            hb.shape(hb_font, buf)
            gids = [info.codepoint for info in buf.glyph_infos]
            if not gids or gids[0] == 0:
                return ("FAIL", f"新增字符「{ch}」在 HarfBuzz 中未能映射有效字形 (GID={gids})")

    return ("PASS", f"ltr/ttb × {len(REGRESSION_FEATURE_SETS)} 组特性与原字体完全一致")


def _inspect_coretext(font_bytes: bytes) -> dict[str, str] | None:
    if platform.system() != "Darwin":
        return None
    try:
        ct = ctypes.CDLL("/System/Library/Frameworks/CoreText.framework/CoreText")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFDataCreate.restype = ctypes.c_void_p
        cf.CFDataCreate.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long]
        ct.CTFontManagerCreateFontDescriptorsFromData.restype = ctypes.c_void_p
        ct.CTFontManagerCreateFontDescriptorsFromData.argtypes = [ctypes.c_void_p]
        ct.CTFontDescriptorCopyAttribute.restype = ctypes.c_void_p
        ct.CTFontDescriptorCopyAttribute.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        utf8 = 0x08000100

        cf_data = cf.CFDataCreate(None, font_bytes, len(font_bytes))
        arr = ct.CTFontManagerCreateFontDescriptorsFromData(cf_data)
        if not arr or cf.CFArrayGetCount(arr) <= 0:
            return None
        desc = cf.CFArrayGetValueAtIndex(arr, 0)

        out: dict[str, str] = {}
        for key, attr in (
            ("family", "NSFontFamilyAttribute"),
            ("style", "NSFontFaceAttribute"),
            ("ps_name", "NSFontNameAttribute"),
        ):
            k_cf = cf.CFStringCreateWithCString(None, attr.encode("utf-8"), utf8)
            v_cf = ct.CTFontDescriptorCopyAttribute(desc, k_cf)
            if v_cf:
                buf = ctypes.create_string_buffer(1024)
                if cf.CFStringGetCString(v_cf, buf, 1024, utf8):
                    out[key] = buf.value.decode("utf-8")
        return out
    except Exception:
        return None


def run_release_check(
    orig_path: Path,
    new_path: Path,
    renamed: bool = False,
    stitched_chars: list[str] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    orig_bytes = orig_path.read_bytes()
    new_bytes = new_path.read_bytes()
    orig_font = TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
    new_font = TTFont(io.BytesIO(new_bytes), recalcTimestamp=False, recalcBBoxes=False)

    orig_order = list(orig_font.getGlyphOrder())
    new_order = list(new_font.getGlyphOrder())
    added_glyphs = new_order[len(orig_order):] if len(new_order) >= len(orig_order) else []

    checks: list[dict[str, str]] = []

    # 0. verify_untouched 底线自检
    untouched = verify_untouched(
        orig_bytes,
        new_bytes,
        added_glyphs=added_glyphs,
        rename_enabled=renamed,
    )
    checks.append({
        "name": "底线自检 (verify_untouched)",
        "status": "PASS" if untouched["ok"] else "FAIL",
        "detail": "原字体未被侵入" if untouched["ok"] else " ; ".join(untouched["errors"]),
    })

    # 1. 二进制与改名规范
    cs_ok, cs_val = verify_sfnt_checksum(new_bytes)
    bin_errs: list[str] = []
    if not cs_ok:
        bin_errs.append(f"校验和 0x{cs_val:08x} != 0xb1b0afba")
    if int(new_font["maxp"].numGlyphs) != len(new_order):
        bin_errs.append("maxp.numGlyphs 不一致")
    if renamed:
        bin_errs.extend(_check_rename_fields(new_font))
    checks.append({
        "name": "1. 二进制与改名字段",
        "status": "PASS" if not bin_errs else "FAIL",
        "detail": f"SFNT=0x{cs_val:08x}, glyphs={len(new_order)}" if not bin_errs else " ; ".join(bin_errs),
    })

    # 2. 轮廓
    out_status, out_errs = _check_outlines(orig_font, new_font, added_glyphs)
    checks.append({
        "name": "2. 新增字形轮廓",
        "status": out_status,
        "detail": f"已检查 {len(added_glyphs)} 个新增字形" if not out_errs else " ; ".join(out_errs),
    })

    # 3. ots-sanitize & fontbakery
    for name, st, det in _check_ots_and_fontbakery(new_path, strict=strict):
        checks.append({"name": f"3. {name}", "status": st, "detail": det})

    # 4. freetype-py
    ft_st, ft_det = _check_freetype_rasterize(new_bytes, strict=strict)
    checks.append({"name": "4. 全库光栅化 (freetype-py)", "status": ft_st, "detail": ft_det})

    # 5. HarfBuzz 排版回归
    hb_st, hb_det = _check_harfbuzz_regression(
        orig_bytes,
        new_bytes,
        stitched_chars or [],
        strict=strict,
    )
    checks.append({"name": "5. 排版回归 (uharfbuzz)", "status": hb_st, "detail": hb_det})

    # 6. 系统识别与哈希
    sha256 = hashlib.sha256(new_bytes).hexdigest()
    ct_info = _inspect_coretext(new_bytes)
    if platform.system() == "Darwin":
        if ct_info and ct_info.get("family") and ct_info.get("ps_name"):
            sys_st = "PASS"
            sys_det = f"CoreText: {ct_info.get('family')} / {ct_info.get('style')} / {ct_info.get('ps_name')} | {len(new_bytes)} bytes | SHA256={sha256[:16]}..."
        else:
            sys_st = "FAIL"
            sys_det = f"CoreText 未能识别字体描述 | {len(new_bytes)} bytes | SHA256={sha256}"
    else:
        sys_st = "PASS"
        sys_det = f"{len(new_bytes)} bytes | SHA256={sha256}"
    checks.append({"name": "6. 系统识别与哈希", "status": sys_st, "detail": sys_det})

    overall_ok = all(c["status"] in ("PASS", "SKIP") for c in checks)
    return {
        "ok": overall_ok,
        "bytes": len(new_bytes),
        "sha256": sha256,
        "coretext": ct_info,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NekoType 发版验收脚本")
    parser.add_argument("orig_ttf", type=Path, help="原始 TTF 文件路径")
    parser.add_argument("new_ttf", type=Path, help="导出 TTF 文件路径")
    parser.add_argument("--renamed", action="store_true", help="是否按发版改名规则校验 name 表与版本号")
    parser.add_argument("--stitched-chars", default="", help="本次拼字新增的字符列表（连续字符串）")
    parser.add_argument("--strict", action="store_true", help="缺少可选工具（ots-sanitize/fontbakery/freetype）时视为失败")
    args = parser.parse_args(argv)

    res = run_release_check(
        args.orig_ttf,
        args.new_ttf,
        renamed=args.renamed,
        stitched_chars=list(args.stitched_chars),
        strict=args.strict,
    )
    print(f"=== NekoType 发版验收报告 ({args.new_ttf.name}) ===")
    print(f"文件大小: {res['bytes']} bytes | SHA-256: {res['sha256']}")
    for c in res["checks"]:
        print(f"  [{c['status']}] {c['name']}: {c['detail']}")
    print("总体结论:", "PASS" if res["ok"] else "FAIL")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
