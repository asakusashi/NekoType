"""
修字台真实对比报告生成（repair/report）
支持两档报告：
1. build_fast_repair_report：用于快速交互档，不触发 diff_fonts，用各修改项即时统计构建概要；
2. build_repair_report：基于缓存的只读 orig_font 与实测 diff_fonts + 核验结果生成真实差异报告；
   支持 post 3.0 的「码位 + 用途」新增字形展示（B2）。
"""

from __future__ import annotations

import io
from typing import Any

from fontTools.ttLib import TTFont

from nekotype.repair.base import RepairContext, RepairItem
from nekotype.repair.items import REPAIR_GROUPS_ORDER


def _format_added_glyph_labels(ctx: RepairContext, glyph_names: list[str]) -> list[str]:
    meta_list = getattr(ctx, "added_glyph_meta", []) or []
    if meta_list:
        labels = [
            f"{m.get('label', m.get('glyph', ''))}（{m.get('purpose', '')}）"
            if m.get("purpose")
            else str(m.get("label") or m.get("glyph") or "")
            for m in meta_list
        ]
        if labels:
            return labels[:30]
    return glyph_names[:30]


def build_fast_repair_report(
    orig_font: TTFont,
    all_items: list[RepairItem],
    cfg_map: dict[str, dict[str, Any]],
    ctx: RepairContext,
    has_any_enabled: bool,
    verify_status: str = "pending",
) -> dict[str, Any]:
    """快速档报告：根据当前启用的修改项即时输出说明，不触发耗时整库字节对比。"""
    orig_tables = set(orig_font.keys()) - {"GlyphOrder"}
    est_tables: set[str] = set()
    est_mod_glyphs: set[str] = set()
    est_tsb_count = 0

    for item in all_items:
        cfg = cfg_map.get(item.id, {})
        if not cfg.get("enabled", False):
            continue
        fp = item.footprint(orig_font, cfg, ctx)
        est_tables |= fp.tables | fp.may_add_tables
        est_mod_glyphs |= fp.modified_glyphs
        if item.id == "vm.tsb":
            est_tsb_count = int((ctx.item_notes.get("vm.tsb") or {}).get("changed", 0))

    empty_diff: dict[str, Any] = {
        "added_tables": [],
        "removed_tables": [],
        "changed_tables": sorted(est_tables & orig_tables),
        "added_glyphs": list(ctx.added_glyphs),
        "modified_glyphs": sorted(est_mod_glyphs),
        "changed_hmtx": [],
        "changed_tsb": ["_"] * est_tsb_count,
        "changed_vadv": [],
        "changed_hhea_fields": [],
        "changed_vhea_fields": [],
        "changed_os2_fields": [],
        "changed_head_fields": [],
        "changed_cmap_cps": [],
        "sfnt_checksum_ok": True,
    }

    untouched_tables = sorted(orig_tables - est_tables)
    grouped: dict[str, list[dict[str, Any]]] = {g: [] for g in REPAIR_GROUPS_ORDER}
    for item in all_items:
        cfg = cfg_map.get(item.id, {})
        grouped.setdefault(item.group, []).append(
            {
                "id": item.id,
                "group": item.group,
                "title": item.title,
                "enabled": bool(cfg.get("enabled", False)),
                "modifies_original_outlines": item.modifies_original_outlines,
                "risk": item.risk,
                "explain": item.explain(cfg, empty_diff, ctx),
            }
        )

    groups_list = [
        {"group": g, "items": grouped.get(g, [])}
        for g in REPAIR_GROUPS_ORDER
        if grouped.get(g)
    ]

    if not has_any_enabled:
        summary = "全部修改项关闭：逐字节保持原字体不变 ✓"
        v_passed = True
        v_status = "passed"
    else:
        summary = "快速预览已更新，后台正在核验改动范围…"
        v_passed = True
        v_status = verify_status

    return {
        "mode": "fast",
        "verify": {
            "status": v_status,
            "passed": v_passed,
            "errors": [],
            "summary": summary,
            "sfnt_checksum_ok": True,
        },
        "tables": {
            "added": sorted(est_tables - orig_tables),
            "removed": [],
            "changed": sorted(est_tables & orig_tables),
            "untouched": untouched_tables,
        },
        "counts": {
            "added_glyphs": len(ctx.added_glyphs),
            "modified_glyphs": len(est_mod_glyphs),
            "changed_hmtx": 0,
            "changed_tsb": est_tsb_count,
            "changed_vadv": 0,
            "changed_cmap_cps": 0,
        },
        "added_glyph_names": _format_added_glyph_labels(ctx, ctx.added_glyphs),
        "modified_glyph_names": sorted(est_mod_glyphs)[:30],
        "groups": groups_list,
    }


def build_repair_report(
    orig_bytes: bytes,
    all_items: list[RepairItem],
    cfg_map: dict[str, dict[str, Any]],
    ctx: RepairContext,
    verify_result: dict[str, Any],
    orig_font: TTFont | None = None,
) -> dict[str, Any]:
    diff = verify_result["diff"]
    orig = orig_font if orig_font is not None else TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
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

    v_status = "passed" if verify_result["passed"] else "failed"

    return {
        "mode": "full",
        "verify": {
            "status": v_status,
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
        "added_glyph_names": _format_added_glyph_labels(ctx, diff.get("added_glyphs", [])),
        "modified_glyph_names": diff.get("modified_glyphs", [])[:30],
        "groups": groups_list,
    }
