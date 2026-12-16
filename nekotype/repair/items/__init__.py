"""
修字台所有修改项注册表（有序执行管线）
"""

from __future__ import annotations

from nekotype.repair.base import RepairItem
from nekotype.repair.items.aat_items import OtDropAatItem
from nekotype.repair.items.gpos_items import GpVhalItem, GpVkrnItem, GpVpalItem
from nekotype.repair.items.ligature_common import (
    ALL_EXCLAIM_COMBOS,
    DEFAULT_EXCLAIM_COMBOS,
    EXTRA_EXCLAIM_COMBOS,
    SLANT_ALL_EX_COMBOS,
    SLANT_MIXED_COMBOS,
)
from nekotype.repair.items.ligature_continuous import (
    LgDashItem,
    LgEllipsisItem,
    LgWaveItem,
)
from nekotype.repair.items.ligature_exclaim import (
    LgExclaimItem,
    LgSlantItem,
    LgSlantLigItem,
)
from nekotype.repair.items.naming_items import NmDropJaItem, NmRenameItem
from nekotype.repair.items.punct_items import (
    PuColonItem,
    PuGridItem,
    PuHPosItem,
    PuKanaItem,
    PuQuoteItem,
    PuVGenItem,
    PuVWireItem,
)
from nekotype.repair.items.vmetrics_items import (
    VmBlankAdvItem,
    VmCreateItem,
    VmLinegapItem,
    VmRecalcItem,
    VmTsbItem,
    VmVadvItem,
    VmVheaSignItem,
)

# 执行顺序至关重要：
# 1. vm.create / 度量基础修正 -> pu.* (pu.grid 先于 pu.h_pos 写入覆盖列表; pu.v_wire 先于 pu.v_gen)
# 2. gp.* (依赖 ctx.vert_map)
# 3. lg.* (lg.slant 先于 lg.slant_lig; 均在 vert_map 建立之后)
# 4. vm.recalc（在全部字形增删完成后重算极值）/ nm.*
ALL_REPAIR_ITEMS: list[RepairItem] = [
    VmCreateItem(),
    VmVheaSignItem(),
    VmBlankAdvItem(),
    VmVadvItem(),
    VmLinegapItem(),
    VmTsbItem(),
    PuGridItem(),
    PuHPosItem(),
    PuVWireItem(),
    PuVGenItem(),
    PuQuoteItem(),
    PuKanaItem(),
    PuColonItem(),
    GpVpalItem(),
    GpVhalItem(),
    GpVkrnItem(),
    OtDropAatItem(),
    LgExclaimItem(),
    LgSlantItem(),
    LgSlantLigItem(),
    LgWaveItem(),
    LgDashItem(),
    LgEllipsisItem(),
    VmRecalcItem(),
    NmRenameItem(),
    NmDropJaItem(),
]

REPAIR_ITEM_MAP: dict[str, RepairItem] = {item.id: item for item in ALL_REPAIR_ITEMS}

REPAIR_GROUPS_ORDER: list[str] = [
    "竖排度量",
    "竖排排版",
    "标点",
    "连字与替代集",
    "命名与版本控制",
]

__all__ = [
    "ALL_REPAIR_ITEMS",
    "REPAIR_ITEM_MAP",
    "REPAIR_GROUPS_ORDER",
    "ALL_EXCLAIM_COMBOS",
    "DEFAULT_EXCLAIM_COMBOS",
    "EXTRA_EXCLAIM_COMBOS",
    "SLANT_ALL_EX_COMBOS",
    "SLANT_MIXED_COMBOS",
]
