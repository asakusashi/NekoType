"""
修字台标点标尺读取与九宫格槽位工具（repair/ruler）
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from nekotype import get_data_dir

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

SMALL_KANA = "ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ"


@lru_cache(maxsize=1)
def load_default_ruler() -> dict[str, Any]:
    path = get_data_dir() / "shenlong_ruler.json"
    return json.loads(path.read_text(encoding="utf-8"))


def get_target_center(
    ruler: dict[str, Any],
    char: str,
    mode: str = "v",
    slot_override: str | None = None,
) -> tuple[float, float] | None:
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
    return SLOT_TARGETS.get(entry.get(role_key, "center"), (0.5, 0.5))


def get_ruler_size(ruler: dict[str, Any], char: str, mode: str = "h") -> tuple[float, float] | None:
    entry = ruler.get("punctuation", {}).get(char)
    if not entry:
        return None
    box = entry.get(mode)
    if not box:
        return None
    return (float(box["w"]), float(box["h"]))
