"""
日式标点标尺模块（ruler）
默认加载内置的神龙明宋 M-S 实测相对坐标表（纯数值，无字体轮廓），
并支持九宫格位置点选与从任意本地 TTF 字体实时量取自定义标尺。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

from nekotype import get_data_dir

# 九宫格及语义槽位对应的归一化字身框目标中心点 (cx, cy)，范围 0..1（y 向上）
SLOT_TARGETS: dict[str, tuple[float, float]] = {
    "tl": (0.22, 0.78),
    "tc": (0.50, 0.78),
    "tr": (0.78, 0.78),
    "ml": (0.22, 0.50),
    "mc": (0.50, 0.50),
    "mr": (0.78, 0.50),
    "bl": (0.22, 0.22),
    "bc": (0.50, 0.22),
    "br": (0.78, 0.22),
    # 语义别名（当标尺缺少个别符号时做默认兜底）
    "bottom_left": (0.22, 0.22),
    "top_right": (0.78, 0.78),
    "right_half": (0.77, 0.50),
    "left_half": (0.23, 0.50),
    "bottom_half": (0.50, 0.22),
    "top_half": (0.50, 0.78),
    "center": (0.50, 0.50),
    "right_top": (0.77, 0.78),
    "left_top": (0.23, 0.78),
    "top_left_prime": (0.77, 0.80),
    "bottom_right_prime": (0.23, 0.20),
}

SLOT_LABELS: dict[str, str] = {
    "ruler": "标尺默认",
    "orig": "原位不动",
    "tl": "左上",
    "tc": "上半居中",
    "tr": "右上",
    "ml": "左半居中",
    "mc": "正中",
    "mr": "右半居中",
    "bl": "左下",
    "bc": "下半居中",
    "br": "右下",
}


@lru_cache(maxsize=1)
def load_default_ruler() -> dict[str, Any]:
    path = get_data_dir() / "shenlong_ruler.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def load_common_chars() -> dict[str, Any]:
    path = get_data_dir() / "common_chars.json"
    return json.loads(path.read_text(encoding="utf-8"))


def get_target_center(
    ruler: dict[str, Any],
    char: str,
    mode: str = "v",
    slot_override: str | None = None,
) -> tuple[float, float] | None:
    """
    返回标点 char 在归一化字身框 [0,1]x[0,1] 内的目标墨迹中心 (cx, cy)。
    - mode: 'h' 横排 / 'v' 竖排
    - slot_override: 'orig' 返回 None（不移动）；'tl'..'br' 返回九宫格坐标；None/'ruler' 使用标尺坐标。
    """
    if slot_override == "orig":
        return None
    if slot_override and slot_override in SLOT_TARGETS:
        return SLOT_TARGETS[slot_override]

    entry = ruler.get("punctuation", {}).get(char)
    if not entry:
        return (0.5, 0.5)

    box = entry.get(mode)
    if box is not None:
        return (float(box["cx"]), float(box["cy"]))

    role_key = "h_role" if mode == "h" else "v_role"
    role = entry.get(role_key, "center")
    return SLOT_TARGETS.get(role, (0.5, 0.5))


def get_ruler_size(ruler: dict[str, Any], char: str, mode: str = "h") -> tuple[float, float] | None:
    entry = ruler.get("punctuation", {}).get(char)
    if not entry:
        return None
    box = entry.get(mode)
    if not box:
        return None
    return (float(box["w"]), float(box["h"]))


def nearest_grid_slot(cx: float, cy: float) -> str:
    """把归一化中心点映射到最近的九宫格键名（tl..br）。"""
    col = "l" if cx < 0.36 else ("r" if cx > 0.64 else "c")
    row = "b" if cy < 0.36 else ("t" if cy > 0.64 else "m")
    return f"{row}{col}"


def measure_custom_ruler(font_path: Path, name: str | None = None) -> dict[str, Any]:
    """从用户本地指定的任意 TTF 字体动态量取标尺坐标表（纯内存返回，不存字体文件）。"""
    base = load_default_ruler()
    font = TTFont(str(font_path))
    upem = float(font["head"].unitsPerEm)
    em_top = 0.88 * upem
    em_bottom = em_top - upem
    cmap = font.getBestCmap() or {}
    gs = font.getGlyphSet()

    vert_map: dict[str, str] = {}
    if "GSUB" in font and font["GSUB"].table.FeatureList and font["GSUB"].table.LookupList:
        gsub = font["GSUB"].table
        lk_idxs = set()
        for fr in gsub.FeatureList.FeatureRecord:
            if fr.FeatureTag == "vert":
                lk_idxs.update(fr.Feature.LookupListIndex)
        for idx in sorted(lk_idxs):
            lk = gsub.LookupList.Lookup[idx]
            for st in lk.SubTable:
                if lk.LookupType == 7:
                    st = st.ExtSubTable
                if hasattr(st, "mapping"):
                    vert_map.update(st.mapping)

    def mbox(gname: str | None) -> dict[str, Any] | None:
        if not gname or gname not in gs:
            return None
        bp = BoundsPen(gs)
        gs[gname].draw(bp)
        if not bp.bounds:
            return None
        x0, y0, x1, y1 = bp.bounds
        nx0, ny0 = round(x0 / upem, 4), round((y0 - em_bottom) / upem, 4)
        nx1, ny1 = round(x1 / upem, 4), round((y1 - em_bottom) / upem, 4)
        return {
            "bbox": [round(x0 / upem, 4), round(y0 / upem, 4), round(x1 / upem, 4), round(y1 / upem, 4)],
            "em_bbox": [nx0, ny0, nx1, ny1],
            "cx": round((nx0 + nx1) / 2, 4),
            "cy": round((ny0 + ny1) / 2, 4),
            "w": round(nx1 - nx0, 4),
            "h": round(ny1 - ny0, 4),
        }

    punct: dict[str, Any] = {}
    for ch, meta in base["punctuation"].items():
        g = cmap.get(ord(ch))
        hb = mbox(g)
        if meta["v_action"] == "keep":
            vb = {**hb, "cx": 0.5, "cy": hb["cy"] if ch in "！？" else 0.5} if hb else meta.get("v")
        else:
            vb = mbox(vert_map.get(g) if g else None) or meta.get("v")
        punct[ch] = {
            **meta,
            "h": hb or meta.get("h"),
            "v": vb,
        }

    return {
        "name": name or f"自定义标尺：{font_path.stem}",
        "source": font_path.name,
        "em_top_ratio": 0.88,
        "em_bottom_ratio": -0.12,
        "punctuation": punct,
        "small_kana": base["small_kana"],
        "small_kana_avg_shift": base["small_kana_avg_shift"],
        "primes": base["primes"],
    }
