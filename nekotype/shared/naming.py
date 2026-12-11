"""
共享无状态改名与字体基础信息模块（naming）
- 发版改名 + 版本号四处同步（head.fontRevision、ID 3、ID 5、Mac/Win 两套记录）
- 独立日文记录清理（langID == 1041 / 0x0411）
- 字体基础元信息读取（只读）
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from fontTools.ttLib import TTFont

from nekotype import APP_CREDIT, APP_EN_NAME
from nekotype.shared.glyph_ops import is_cff_font, is_cid_cff_font

RBIBI_STYLES = {"Regular", "Italic", "Bold", "Bold Italic"}


def _ascii_slug(text: str, fallback: str = "NekoFont") -> str:
    parts = re.findall(r"[A-Za-z0-9]+", text)
    joined = "".join(parts)
    return joined or fallback


def _make_postscript_name(clean_base: str, new_rev: float, style: str) -> str:
    """构造纯 ASCII 且 <= 29 字符的 PostScript 名（ID 6）。"""
    style_map = {
        "Regular": "Reg",
        "Italic": "Ital",
        "Bold": "Bold",
        "Bold Italic": "BdIt",
    }
    style_tag = style_map.get(style, _ascii_slug(style, "Reg")[:5])
    rev_tag = f"v{int(round(new_rev * 1000))}"
    suffix = f"-{style_tag}-{rev_tag}"
    base = _ascii_slug(clean_base, "")
    if not base:
        h4 = hashlib.md5(clean_base.encode("utf-8")).hexdigest()[:4].upper()
        base = f"Neko{h4}"
    max_base = max(4, 29 - len(suffix))
    return (base[:max_base] + suffix)[:29]


def drop_japanese_names(font: TTFont) -> int:
    """单独清理 name 表中的日文记录（langID == 0x0411 / 1041），返回移除条数。"""
    if "name" not in font:
        return 0
    name_tbl = font["name"]
    before = len(name_tbl.names)
    name_tbl.names = [r for r in name_tbl.names if r.langID != 0x0411]
    return before - len(name_tbl.names)


def rename_font_for_export(
    font: TTFont,
    base_family: str,
    bump_mode: str = "minor",
    custom_family: str = "",
    include_credit: bool = False,
    drop_ja: bool = True,
) -> dict[str, Any]:
    """
    发版改名：
    1. 可选删除日文记录（langID == 1041 / 0x0411）
    2. 写入 Windows 3/1/1033（含中文族名时同时写 3/1/2052）与 Mac 1/0/0 两套记录
    3. PostScript 名（ID 6）纯 ASCII 且 <= 29 字符
    4. 标准 RBIBI 字重不写 ID 16/17
    5. 版本号同步更新 head.fontRevision、ID 3、ID 5（minor +0.001 / major +0.1）
    """
    orig_rev = float(font["head"].fontRevision)
    delta = 0.1 if bump_mode == "major" else 0.001
    new_rev = round(orig_rev + delta, 3)
    ver_num_str = f"{new_rev:.3f}"

    name_tbl = font["name"]
    orig_sub_rec = (
        name_tbl.getName(17, 3, 1, 0x0409)
        or name_tbl.getName(2, 3, 1, 0x0409)
        or name_tbl.getName(2, 1, 0, 0)
    )
    subfamily = orig_sub_rec.toUnicode().strip() if orig_sub_rec else "Regular"
    if not subfamily:
        subfamily = "Regular"

    clean_base = re.sub(r"\s+v\d+\.\d+$", "", base_family).strip()
    clean_base = re.sub(r"[（(]\s*(?:整修|拼字)\s*v?[\d.]+\s*[）)]$", "", clean_base).strip()
    clean_base = clean_base or "NekoType"

    if custom_family.strip():
        new_family = custom_family.strip()
        ps_base = re.sub(r"\s+v\d+\.\d+$", "", new_family).strip() or clean_base
    else:
        new_family = f"{clean_base} v{ver_num_str}"
        ps_base = clean_base

    ps_name = _make_postscript_name(ps_base, new_rev, subfamily)
    ver_str = f"Version {ver_num_str}"
    unique_id = f"{ver_num_str};NKTY;{ps_name}"
    full_name = new_family if subfamily == "Regular" else f"{new_family} {subfamily}"

    replace_ids = {1, 2, 3, 4, 5, 6, 16, 17, 18}
    name_tbl.names = [
        r for r in name_tbl.names
        if (not drop_ja or r.langID != 0x0411) and r.nameID not in replace_ids
    ]

    is_rbibi = subfamily in RBIBI_STYLES

    langs = [0x0409]
    if any(ord(ch) > 127 for ch in new_family):
        langs.append(0x0804)
    for lang_id in langs:
        name_tbl.setName(new_family, 1, 3, 1, lang_id)
        name_tbl.setName(subfamily, 2, 3, 1, lang_id)
        name_tbl.setName(unique_id, 3, 3, 1, lang_id)
        name_tbl.setName(full_name, 4, 3, 1, lang_id)
        name_tbl.setName(ver_str, 5, 3, 1, lang_id)
        name_tbl.setName(ps_name, 6, 3, 1, lang_id)
        if not is_rbibi:
            name_tbl.setName(new_family, 16, 3, 1, lang_id)
            name_tbl.setName(subfamily, 17, 3, 1, lang_id)

    ascii_base = _ascii_slug(ps_base, "")
    if not ascii_base:
        h4 = hashlib.md5(new_family.encode("utf-8")).hexdigest()[:4].upper()
        ascii_base = f"Neko{h4}"
    mac_family = f"{ascii_base} v{ver_num_str}"
    mac_full = mac_family if subfamily == "Regular" else f"{mac_family} {subfamily}"
    mac_sub = subfamily if subfamily.isascii() else "Regular"

    name_tbl.setName(mac_family, 1, 1, 0, 0)
    name_tbl.setName(mac_sub, 2, 1, 0, 0)
    name_tbl.setName(unique_id, 3, 1, 0, 0)
    name_tbl.setName(mac_full, 4, 1, 0, 0)
    name_tbl.setName(ver_str, 5, 1, 0, 0)
    name_tbl.setName(ps_name, 6, 1, 0, 0)
    if not is_rbibi:
        name_tbl.setName(mac_family, 16, 1, 0, 0)
        name_tbl.setName(mac_sub, 17, 1, 0, 0)

    if include_credit:
        name_tbl.setName(f"Stitched with {APP_EN_NAME} ({APP_CREDIT})", 10, 3, 1, 0x0409)

    if is_cff_font(font) and font["CFF "].cff.fontNames:
        font["CFF "].cff.fontNames[0] = ps_name

    font["head"].fontRevision = new_rev
    return {
        "family": new_family,
        "subfamily": subfamily,
        "ps_name": ps_name,
        "version": ver_str,
        "font_revision": ver_num_str,
        "orig_revision": f"{orig_rev:.3f}",
    }


def get_font_basic_info(font: TTFont, file_name: str = "", font_bytes: bytes = b"") -> dict[str, Any]:
    """提取原字体基础元信息（只读）。"""
    upem = int(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    cjk_count = sum(1 for cp in cmap if 0x4E00 <= cp <= 0x9FFF)
    name_tbl = font["name"]

    def best_name(nid: int) -> str:
        for lang in (0x0804, 0x0404, 0x0411, 0x0409):
            rec = name_tbl.getName(nid, 3, 1, lang)
            if rec:
                return rec.toUnicode().strip()
        for r in name_tbl.names:
            if r.nameID == nid:
                try:
                    return r.toUnicode().strip()
                except Exception:
                    pass
        return ""

    family = best_name(16) or best_name(1) or file_name.rsplit(".", 1)[0]
    subfamily = best_name(17) or best_name(2) or "Regular"
    ps_name = best_name(6)
    rev = float(font["head"].fontRevision)
    version_str = best_name(5) or f"Version {rev:.3f}"
    full_sha = hashlib.sha256(font_bytes).hexdigest() if font_bytes else ""
    ja_count = sum(1 for r in name_tbl.names if r.langID == 0x0411)

    return {
        "file_name": file_name,
        "family": family,
        "subfamily": subfamily,
        "ps_name": ps_name,
        "version": version_str,
        "font_revision": f"{rev:.3f}",
        "font_format": "otf" if is_cff_font(font) else "ttf",
        "is_cid": is_cid_cff_font(font),
        "upem": upem,
        "num_glyphs": len(font.getGlyphOrder()),
        "cmap_count": len(cmap),
        "cjk_basic_count": cjk_count,
        "has_vmtx": "vmtx" in font and "vhea" in font,
        "has_hdmx": "hdmx" in font,
        "has_ltsh": "LTSH" in font,
        "has_vorg": "VORG" in font,
        "ja_name_count": ja_count,
        "font_hash": full_sha[:16],
        "sha256": full_sha,
    }
