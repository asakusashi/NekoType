#!/usr/bin/env python3
"""
NekoType 离线数据构建脚本（仅需在更新标尺或字表时运行）
咲良田的野猫汉化组制作

产出文件（写入 nekotype/data/）：
1. shenlong_ruler.json — 从标尺字体提取的纯相对坐标标点位置表（不含任何字体轮廓）
2. ids_compact.tsv     — 精简版 cjkvi-ids 汉字拆字表（支持 ⿰ / ⿱ 及常见结构）
3. common_chars.json   — 汉化常用字表（简体 GB2312 一级 / 繁体 Big5 常用差异 / 日文 JIS 一级）
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "nekotype" / "data"

# 标点与小假名清单（覆盖日式横排/竖排规范）
PUNCT_CATEGORIES: dict[str, dict[str, Any]] = {
    # 句读点：横排左下，竖排右上
    "、": {"group": "stop", "h_role": "bottom_left", "v_action": "translate", "v_role": "top_right", "fe_cps": [0xFE11]},
    "。": {"group": "stop", "h_role": "bottom_left", "v_action": "translate", "v_role": "top_right", "fe_cps": [0xFE12]},
    "，": {"group": "stop", "h_role": "bottom_left", "v_action": "translate", "v_role": "top_right", "fe_cps": [0xFE10]},
    "．": {"group": "stop", "h_role": "bottom_left", "v_action": "translate", "v_role": "top_right", "fe_cps": []},
    # 开括号：横排靠右半格，竖排顺时针旋转 90° 后靠下半格
    "「": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE41]},
    "『": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE43]},
    "（": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE35]},
    "《": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE3D]},
    "〈": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE3F]},
    "【": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE3B]},
    "〔": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE39]},
    "〖": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE17]},
    "｛": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE37]},
    "［": {"group": "open", "h_role": "right_half", "v_action": "rotate90", "v_role": "bottom_half", "fe_cps": [0xFE47]},
    # 闭括号：横排靠左半格，竖排顺时针旋转 90° 后靠上半格
    "」": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE42]},
    "』": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE44]},
    "）": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE36]},
    "》": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE3E]},
    "〉": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE40]},
    "】": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE3C]},
    "〕": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE3A]},
    "〗": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE18]},
    "｝": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE38]},
    "］": {"group": "close", "h_role": "left_half", "v_action": "rotate90", "v_role": "top_half", "fe_cps": [0xFE48]},
    # 居中不旋转（日式规范：！？：；・ 竖排保持原样居中，不接中式偏右 FE13..FE16）
    "！": {"group": "center", "h_role": "center", "v_action": "keep", "v_role": "center", "fe_cps": []},
    "？": {"group": "center", "h_role": "center", "v_action": "keep", "v_role": "center", "fe_cps": []},
    "：": {"group": "center", "h_role": "center", "v_action": "keep", "v_role": "center", "fe_cps": []},
    "；": {"group": "center", "h_role": "center", "v_action": "keep", "v_role": "center", "fe_cps": []},
    "・": {"group": "center", "h_role": "center", "v_action": "keep", "v_role": "center", "fe_cps": []},
    "·": {"group": "center", "h_role": "center", "v_action": "keep", "v_role": "center", "fe_cps": []},
    # 线状 / 省略号 / 长音：竖排旋转 90° 居中
    "…": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": [0xFE19, 0x205D]},
    "—": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": [0xFE31]},
    "―": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": [0xFE31]},
    "～": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": []},
    "〜": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": []},
    "ー": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": []},
    "－": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": []},
    "‥": {"group": "line", "h_role": "center", "v_action": "rotate90", "v_role": "center", "fe_cps": [0xFE30, 0x205A]},
    # 弯引号：竖排默认可切换为 〝 〟（U+301D / U+301F）
    "“": {"group": "quote_open", "h_role": "right_top", "v_action": "quote_to_prime", "v_role": "top_left_prime", "fe_cps": [0x301D]},
    "”": {"group": "quote_close", "h_role": "left_top", "v_action": "quote_to_prime", "v_role": "bottom_right_prime", "fe_cps": [0x301F, 0x301E]},
    "‘": {"group": "quote_open", "h_role": "right_top", "v_action": "quote_to_prime", "v_role": "top_left_prime", "fe_cps": [0x301D]},
    "’": {"group": "quote_close", "h_role": "left_top", "v_action": "quote_to_prime", "v_role": "bottom_right_prime", "fe_cps": [0x301F, 0x301E]},
}

SMALL_KANA = "ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ"


def get_vert_map(font: TTFont) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if "GSUB" not in font:
        return mapping
    gsub = font["GSUB"].table
    if not gsub.FeatureList or not gsub.LookupList:
        return mapping
    lookups = set()
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == "vert":
            lookups.update(fr.Feature.LookupListIndex)
    for idx in sorted(lookups):
        lk = gsub.LookupList.Lookup[idx]
        for st in lk.SubTable:
            if lk.LookupType == 7:
                st = st.ExtSubTable
            if hasattr(st, "mapping"):
                mapping.update(st.mapping)
    return mapping


def measure_box(gs: Any, gname: str, upem: float, em_bottom: float) -> dict[str, Any] | None:
    bp = BoundsPen(gs)
    gs[gname].draw(bp)
    if not bp.bounds:
        return None
    x0, y0, x1, y1 = bp.bounds
    # 归一化到 [0, 1] x [0, 1] 字身框坐标系（x: 0..upem, y: em_bottom..em_bottom+upem）
    nx0 = round(x0 / upem, 4)
    ny0 = round((y0 - em_bottom) / upem, 4)
    nx1 = round(x1 / upem, 4)
    ny1 = round((y1 - em_bottom) / upem, 4)
    return {
        "bbox": [round(x0 / upem, 4), round(y0 / upem, 4), round(x1 / upem, 4), round(y1 / upem, 4)],
        "em_bbox": [nx0, ny0, nx1, ny1],
        "cx": round((nx0 + nx1) / 2, 4),
        "cy": round((ny0 + ny1) / 2, 4),
        "w": round(nx1 - nx0, 4),
        "h": round(ny1 - ny0, 4),
    }


def build_ruler(font_path: Path, out_path: Path) -> None:
    f = TTFont(str(font_path))
    upem = float(f["head"].unitsPerEm)
    em_top = 0.88 * upem
    em_bottom = em_top - upem
    cmap = f.getBestCmap() or {}
    gs = f.getGlyphSet()
    vert_map = get_vert_map(f)

    entries: dict[str, Any] = {}
    for ch, meta in PUNCT_CATEGORIES.items():
        g = cmap.get(ord(ch))
        h_box = measure_box(gs, g, upem, em_bottom) if g else None
        vg = vert_map.get(g) if g else None
        # 若日式规范要求 keep（！？：；・），竖排参考位置也取居中不旋转
        if meta["v_action"] == "keep":
            v_box = None
            if h_box:
                v_box = {
                    **h_box,
                    "cx": 0.5,
                    "cy": h_box["cy"] if ch in "！？" else 0.5,
                }
        else:
            v_box = measure_box(gs, vg, upem, em_bottom) if vg else None
            # 对引号若没有直接 vert，参考 U+301D / U+301F
            if v_box is None and meta["v_action"] == "quote_to_prime":
                for cp in meta["fe_cps"]:
                    qg = cmap.get(cp)
                    if qg:
                        v_box = measure_box(gs, qg, upem, em_bottom)
                        if v_box:
                            break
        entries[ch] = {
            "cp": f"U+{ord(ch):04X}",
            **meta,
            "h": h_box,
            "v": v_box,
        }

    small_kana_entries: dict[str, Any] = {}
    dx_list, dy_list = [], []
    for ch in SMALL_KANA:
        g = cmap.get(ord(ch))
        if not g:
            continue
        hb = measure_box(gs, g, upem, em_bottom)
        vg = vert_map.get(g)
        vb = measure_box(gs, vg, upem, em_bottom) if vg else None
        if hb and vb:
            dx = round(vb["cx"] - hb["cx"], 4)
            dy = round(vb["cy"] - hb["cy"], 4)
            dx_list.append(dx)
            dy_list.append(dy)
            small_kana_entries[ch] = {
                "cp": f"U+{ord(ch):04X}",
                "h": hb,
                "v": vb,
                "dx": dx,
                "dy": dy,
            }
        elif hb:
            small_kana_entries[ch] = {
                "cp": f"U+{ord(ch):04X}",
                "h": hb,
                "v": None,
                "dx": 0.11,
                "dy": 0.12,
            }

    avg_dx = round(sum(dx_list) / len(dx_list), 4) if dx_list else 0.11
    avg_dy = round(sum(dy_list) / len(dy_list), 4) if dy_list else 0.12

    # 补充默认引号 〝 〟 坐标
    primes = {}
    for ch in ("〝", "〞", "〟"):
        g = cmap.get(ord(ch))
        if g:
            primes[ch] = measure_box(gs, g, upem, em_bottom)

    payload = {
        "name": "神龙明宋 M-S 日式标尺（纯相对坐标）",
        "source": "Shenlong MingSong M-S (normalized metrics only, no glyph outlines)",
        "producer": "咲良田的野猫汉化组制作",
        "em_top_ratio": 0.88,
        "em_bottom_ratio": -0.12,
        "punctuation": entries,
        "small_kana": small_kana_entries,
        "small_kana_avg_shift": {"dx": avg_dx, "dy": avg_dy},
        "primes": primes,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote ruler: {out_path} ({len(entries)} punct, {len(small_kana_entries)} small kana, avg shift=({avg_dx},{avg_dy}))")


def _clean_ids_expr(expr: str) -> str:
    # 去掉区域标记 [G] [T] [J] [K] [V] [U] 等
    return re.sub(r"\[[A-Z]+\]", "", expr).strip()


def _parse_binary_ids(expr: str) -> tuple[str, str, str] | None:
    """若表达式是顶层二元 ⿰(左右) 或 ⿱(上下) 拆字，返回 (op, partA, partB)。"""
    if not expr or expr[0] not in ("⿰", "⿱"):
        return None
    op = expr[0]
    # 使用栈解析两个完整子树
    idc_arity = {
        "⿰": 2, "⿱": 2, "⿲": 3, "⿳": 3,
        "⿴": 2, "⿵": 2, "⿶": 2, "⿷": 2,
        "⿸": 2, "⿹": 2, "⿺": 2, "⿻": 2,
    }

    def consume(idx: int) -> tuple[str, int] | None:
        if idx >= len(expr):
            return None
        ch = expr[idx]
        if ch == "&":
            # 实体引用如 &CDP-89AE;
            end = expr.find(";", idx)
            if end == -1:
                return None
            return expr[idx : end + 1], end + 1
        if ch in idc_arity:
            need = idc_arity[ch]
            cur = idx + 1
            for _ in range(need):
                sub = consume(cur)
                if sub is None:
                    return None
                _, cur = sub
            return expr[idx:cur], cur
        return ch, idx + 1

    first = consume(1)
    if not first:
        return None
    part_a, nxt = first
    second = consume(nxt)
    if not second:
        return None
    part_b, end = second
    if end != len(expr):
        return None
    return op, part_a, part_b


def build_ids(ids_src: Path, out_path: Path) -> None:
    rows: list[str] = []
    # 收录 CJK 基本区 (4E00-9FFF)、扩展 A (3400-4DBF)、兼容汉字 (F900-FAFF) 及扩展 B 常用区 (20000-2A6DF)
    kept = 0
    binary_count = 0
    with ids_src.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            ch = parts[1]
            if len(ch) != 1:
                continue
            cp = ord(ch)
            if not (
                0x3400 <= cp <= 0x4DBF
                or 0x4E00 <= cp <= 0x9FFF
                or 0xF900 <= cp <= 0xFAFF
            ):
                continue
            # 优先挑含 ⿰ 或 ⿱ 且不含实体引用 & 的表达式，优先 G/T/J
            raw_exprs = parts[2:]
            best_exprs: list[str] = []
            seen: set[str] = set()
            for raw in raw_exprs:
                clean = _clean_ids_expr(raw)
                if not clean or clean == ch or clean in seen:
                    continue
                seen.add(clean)
                best_exprs.append(clean)
            if not best_exprs:
                continue
            # 排序：二元 ⿰/⿱ 且无 &CDP; 优先
            def score(e: str) -> tuple[int, int, int]:
                parsed = _parse_binary_ids(e)
                is_bin = 0 if parsed else 1
                has_ent = 1 if "&" in e else 0
                is_simple = 0 if (parsed and len(parsed[1]) == 1 and len(parsed[2]) == 1) else 1
                return (is_bin, has_ent, is_simple)

            best_exprs.sort(key=score)
            top = best_exprs[:2]
            if _parse_binary_ids(top[0]):
                binary_count += 1
            rows.append(f"{ch}\t{'|'.join(top)}")
            kept += 1

    header = "# Compact CJKVI/CHISE IDS table (BMP CJK + Ext-A + Compat)\n"
    out_path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    size_kb = out_path.stat().st_size / 1024
    print(f"Wrote IDS: {out_path} ({kept} chars, {binary_count} binary ⿰/⿱, {size_kb:.1f} KB)")


def build_common_chars(out_path: Path) -> None:
    # 1. 简体常用：GB2312 一级汉字（16~55 区，3755 字）
    gb_l1: list[str] = []
    for row in range(16, 56):
        for col in range(1, 95):
            if row == 55 and col >= 90:
                continue
            b = bytes([row + 0xA0, col + 0xA0])
            try:
                ch = b.decode("gb2312")
                if "\u4e00" <= ch <= "\u9fff":
                    gb_l1.append(ch)
            except UnicodeDecodeError:
                pass
    # 补充漫画汉化高频简体/拟声字
    manga_extra = "嗯哼呗嘛咯哒咧喵嗷呜哇咔啪砰咚哗啦唰嗖嘟哔咯咯哒喔唷呐咦诶欸哦噢哈嘿嘻嘎吱嗒嘀噗呲咕噜"
    for ch in manga_extra:
        if "\u4e00" <= ch <= "\u9fff" and ch not in gb_l1:
            gb_l1.append(ch)
    gb_set = set(gb_l1)

    # 2. 繁体常用：Big5 常用字（0xA440..0xC67E），保留完整清单并记录与简体一级差异子集
    big5_all: list[str] = []
    seen_b5: set[str] = set()
    for hi in range(0xA4, 0xC7):
        lo_ranges = [range(0x40, 0x7F), range(0xA1, 0xFF)]
        for r in lo_ranges:
            for lo in r:
                if hi == 0xC6 and lo > 0x7E:
                    continue
                try:
                    ch = bytes([hi, lo]).decode("big5")
                    if "\u4e00" <= ch <= "\u9fff" and ch not in seen_b5:
                        seen_b5.add(ch)
                        big5_all.append(ch)
                except UnicodeDecodeError:
                    pass
    trad_diff = [ch for ch in big5_all if ch not in gb_set]

    # 3. 日文常用：JIS X 0208 第一水准汉字（16~47 区，2965 字）
    jis_l1: list[str] = []
    seen_jis: set[str] = set()
    for row in range(16, 48):
        for col in range(1, 95):
            if row == 47 and col > 51:
                continue
            try:
                ch = bytes([row + 0xA0, col + 0xA0]).decode("euc_jp")
                if "\u4e00" <= ch <= "\u9fff" and ch not in seen_jis:
                    seen_jis.add(ch)
                    jis_l1.append(ch)
            except UnicodeDecodeError:
                pass
    jp_diff = [ch for ch in jis_l1 if ch not in gb_set]

    payload = {
        "producer": "咲良田的野猫汉化组制作",
        "sets": {
            "sc_l1": {
                "label": "简体常用（GB2312 一级 + 漫画高频）",
                "chars": "".join(gb_l1),
                "count": len(gb_l1),
            },
            "tc_common": {
                "label": "繁体常用（Big5 常用差异字）",
                "chars": "".join(trad_diff[:2600]),
                "count": len(trad_diff[:2600]),
            },
            "jp_l1": {
                "label": "日文汉字（JIS 一级差异字）",
                "chars": "".join(jp_diff),
                "count": len(jp_diff),
            },
        },
        # 用于自动判断「标准 / 手写」与计算手写竖排平均中线的代表汉字
        "probe_chars": "的一是不了人我在有他这为之大来以个中上们到说国和地也子时道出而要于就下得可你年生自会那后能对着事其里所去行过家十用发天如然作方成者多日都三小军二无同么经法当起与好看学进种将还分此心前面又定见只主没公从明月山水木火土金文字声色风雨花草星云海空心手口目耳鼻足",
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote common chars: {out_path} (SC={len(gb_l1)}, TC_diff={len(trad_diff[:2600])}, JP_diff={len(jp_diff)})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build offline data files for NekoType")
    parser.add_argument(
        "--ruler-font",
        default=os.path.expanduser("~/Library/Fonts/神龙明宋 M-S 20251023223044.ttf"),
        help="Path to ruler TTF font",
    )
    parser.add_argument(
        "--ids-src",
        required=True,
        help="Path to cjkvi-ids ids.txt",
    )
    args = parser.parse_args()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    build_ruler(Path(args.ruler_font), DATA_DIR / "shenlong_ruler.json")
    build_ids(Path(args.ids_src), DATA_DIR / "ids_compact.tsv")
    build_common_chars(DATA_DIR / "common_chars.json")


if __name__ == "__main__":
    main()
