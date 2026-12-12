"""连字与替代集修改项聚合入口（向后兼容导出，内部已按 O4 拆分为 3 个子模块）。"""

from __future__ import annotations

from nekotype.repair.items.ligature_common import (
    ALL_EXCLAIM_COMBOS,
    DEFAULT_EXCLAIM_COMBOS,
    EXTRA_EXCLAIM_COMBOS,
    SLANT_ALL_EX_COMBOS,
    SLANT_MIXED_COMBOS,
)
from nekotype.repair.items.ligature_continuous import LgDashItem, LgEllipsisItem, LgWaveItem
from nekotype.repair.items.ligature_exclaim import LgExclaimItem, LgSlantItem, LgSlantLigItem

__all__ = [
    "ALL_EXCLAIM_COMBOS",
    "DEFAULT_EXCLAIM_COMBOS",
    "EXTRA_EXCLAIM_COMBOS",
    "SLANT_ALL_EX_COMBOS",
    "SLANT_MIXED_COMBOS",
    "LgExclaimItem",
    "LgSlantItem",
    "LgSlantLigItem",
    "LgWaveItem",
    "LgDashItem",
    "LgEllipsisItem",
]
