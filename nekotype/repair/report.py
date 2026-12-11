"""
修字台真实对比报告生成（repair/report）
依据实测 diff_fonts 与改动范围核验结果，调用每个 RepairItem.explain() 构造真实可读报告。
"""

from __future__ import annotations

import io
from typing import Any

from fontTools.ttLib import TTFont

from nekotype.repair.base import RepairContext, RepairItem
from nekotype.repair.items import REPAIR_GROUPS_ORDER


def build_repair_report(
    orig_bytes: bytes,
    all_items: list[RepairItem],
    cfg_map: dict[str, dict[str, Any]],
    ctx: RepairContext,
    verify_result: dict[str, Any],
) -> dict[str, Any]:
    diff = verify_result["diff"]
    orig = TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
    orig_tables = set(orig.keys()) - {"GlyphOrder"}
    touched_tables = set(diff.get("changed_tables", [])) | set(diff.get("added_tables", []))
    untouched_tables = sorted(orig_tables - touched_tables)

    grouped: dict[str, list[dict[str, Any]]] = {g: [] for g in REPAIR_GROUPS_ORDER}
    for item in all_items:
        cfg = cfg_map.get(item.id, {})
        enabled = bool(cfg.get("enabled", False))
        entry = {
            "id": item.id,
            "group": item.group,
            "title": item.title,
            "enabled": enabled,
            "modifies_original_outlines": item.modifies_original_outlines,
            "risk": item.risk,
            "explain": item.explain(cfg, diff, ctx),
        }
        grouped.setdefault(item.group, []).append(entry)

    groups_list = [
        {"group": g, "items": grouped.get(g, [])}
        for g in REPAIR_GROUPS_ORDER
        if grouped.get(g)
    ]

    return {
        "verify": {
            "passed": verify_result["passed"],
            "errors": verify_result["errors"],
            "summary": verify_result["summary"],
            "sfnt_checksum_ok": bool(diff.get("sfnt_checksum_ok", False)),
        },
        "tables": {
            "added": diff.get("added_tables", []),
            "removed": diff.get("removed_tables", []),
            "changed": diff.get("changed_tables", []),
            "untouched": untouched_tables,
        },
        "counts": {
            "added_glyphs": len(diff.get("added_glyphs", [])),
            "modified_glyphs": len(diff.get("modified_glyphs", [])),
            "changed_hmtx": len(diff.get("changed_hmtx", [])),
            "changed_tsb": len(diff.get("changed_tsb", [])),
            "changed_vadv": len(diff.get("changed_vadv", [])),
            "changed_cmap_cps": len(diff.get("changed_cmap_cps", [])),
        },
        "added_glyph_names": diff.get("added_glyphs", [])[:30],
        "modified_glyph_names": diff.get("modified_glyphs", [])[:30],
        "groups": groups_list,
    }
