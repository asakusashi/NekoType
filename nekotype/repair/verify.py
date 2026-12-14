"""
修字台动态改动范围核验（repair/verify）
依据《修字台设计意见稿》第八节：
1. 用 diff_fonts 实测原字体与产出字体之间到底改了哪些表、哪些字段、哪些字形
2. 与所有已启用修改项声明的 Footprint 并集逐一核对，任何越界在导出时硬性拒绝
3. 校验新增字形的轮廓方向（TTF AreaPen < 0，CFF AreaPen > 0）、整数坐标及 CFF 宽度
4. 校验 SFNT head.checkSumAdjustment 与全表校验和 0xb1b0afba
"""

from __future__ import annotations

import io
from typing import Any

from fontTools.ttLib import TTFont

from nekotype.repair.base import Footprint, RepairContext, RepairItem
from nekotype.shared.sfnt_check import PASSIVE_TABLES, check_new_glyph_outline, diff_fonts


def verify_repair_footprint(
    orig_bytes: bytes,
    new_bytes: bytes,
    enabled_items: list[RepairItem],
    cfg_map: dict[str, dict[str, Any]],
    new_font: TTFont,
    ctx: RepairContext,
    orig_font: TTFont | None = None,
) -> dict[str, Any]:
    """
    基于只读原字体与保存后实际字节，动态核验所有改动是否严格落在声明 Footprint 内。
    B1 修复：始终使用从 new_bytes 重新读回的 parsed_new_font，并按 GID 索引（added_gids）检查新增字形，
    彻底避免 post 3.0 格式保存重开后字形名变成 glyphNNNNN 导致 KeyError。
    """
    ro_orig = orig_font if orig_font is not None else TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
    parsed_new = TTFont(io.BytesIO(new_bytes), recalcTimestamp=False, recalcBBoxes=False)

    # 先注入九宫格覆盖表，以便 pu.h_pos.footprint() 精确排除已覆盖标点
    pu_grid_cfg = cfg_map.get("pu.grid", {})
    if pu_grid_cfg.get("enabled", False):
        ctx.item_notes["pu.grid.cfg_h"] = dict(pu_grid_cfg.get("h_overrides") or {})
    else:
        ctx.item_notes.setdefault("pu.grid.cfg_h", {})

    merged = Footprint()
    for item in enabled_items:
        cfg = cfg_map.get(item.id, {})
        fp = item.footprint(ro_orig, cfg, ctx)
        merged.merge(fp)

    diff = diff_fonts(orig_bytes, new_bytes, orig_font=ro_orig, new_font=parsed_new)
    errors: list[str] = []

    if not enabled_items:
        if orig_bytes != new_bytes:
            errors.append("未启用任何修字项，但导出字节与原字体不一致")
        return {
            "passed": len(errors) == 0,
            "errors": errors,
            "diff": diff,
            "summary": "全部修改项关闭：逐字节保持原字体不变 ✓" if not errors else errors[0],
        }

    # 1. 不允许意外删除表
    extra_removed_tables = sorted(set(diff["removed_tables"]) - merged.may_remove_tables)
    if extra_removed_tables:
        errors.append(f"意外删除了原表：{', '.join(extra_removed_tables)}")

    # 2. 新增表必须落在 may_add_tables 内
    extra_added_tables = sorted(set(diff["added_tables"]) - merged.may_add_tables)
    if extra_added_tables:
        errors.append(f"越界新增了未声明的表：{', '.join(extra_added_tables)}")

    # 3. 改动的已有表必须落在 declared tables | may_add_tables | PASSIVE_TABLES 内
    allowed_tables = set(merged.tables) | set(merged.may_add_tables) | set(PASSIVE_TABLES)
    if merged.allow_new_glyphs:
        allowed_tables |= {"hdmx", "LTSH", "VORG"} & (set(ro_orig.keys()) | set(parsed_new.keys()))
        if "hmtx" in merged.tables and "hhea" in parsed_new:
            allowed_tables.add("hhea")
        if "vmtx" in merged.tables and "vhea" in parsed_new:
            allowed_tables.add("vhea")
    extra_changed_tables = sorted(set(diff["changed_tables"]) - allowed_tables)
    if extra_changed_tables:
        errors.append(f"越界改动了未声明的原表：{', '.join(extra_changed_tables)}")

    # 4. 原轮廓修改检查
    extra_mod_glyphs = sorted(set(diff["modified_glyphs"]) - merged.modified_glyphs)
    if extra_mod_glyphs:
        preview = ", ".join(extra_mod_glyphs[:8])
        more = f" 等共 {len(extra_mod_glyphs)} 个" if len(extra_mod_glyphs) > 8 else ""
        errors.append(f"越界改动了未授权的原字形轮廓：{preview}{more}")

    # 5. hmtx 步进/lsb 检查
    extra_hmtx = sorted(set(diff["changed_hmtx"]) - merged.allowed_hmtx_glyphs)
    if extra_hmtx:
        preview = ", ".join(extra_hmtx[:8])
        errors.append(f"越界改动了未声明字形的 hmtx：{preview}（共 {len(extra_hmtx)} 个）")

    # 6. vmtx 检查（区分全表 tsb 重算与局部字形）
    if not merged.allow_all_vmtx_tsb:
        extra_tsb = sorted(set(diff["changed_tsb"]) - merged.allowed_vmtx_tsb_glyphs)
        if extra_tsb:
            preview = ", ".join(extra_tsb[:8])
            errors.append(f"越界改动了原字形 vmtx.tsb：{preview}（共 {len(extra_tsb)} 个）")

    extra_vadv = sorted(set(diff["changed_vadv"]) - merged.allowed_vmtx_adv_glyphs)
    if extra_vadv:
        preview = ", ".join(extra_vadv[:8])
        errors.append(f"越界改动了原字形 vmtx.advance：{preview}（共 {len(extra_vadv)} 个）")

    # 7. 表头字段检查
    auto_hhea = {"numberOfHMetrics", "advanceWidthMax", "minLeftSideBearing", "minRightSideBearing", "xMaxExtent"} if merged.allow_new_glyphs else set()
    allowed_hhea = set(merged.hhea_fields) | auto_hhea
    extra_hhea = sorted(set(diff["changed_hhea_fields"]) - allowed_hhea)
    if extra_hhea:
        errors.append(f"越界改动了 hhea 字段：{', '.join(extra_hhea)}")

    auto_vhea = {"numberOfVMetrics", "numOfLongVerMetrics", "advanceHeightMax", "minTopSideBearing", "minBottomSideBearing", "yMaxExtent"} if merged.allow_new_glyphs else set()
    allowed_vhea = set(merged.vhea_fields) | auto_vhea
    extra_vhea = sorted(set(diff["changed_vhea_fields"]) - allowed_vhea)
    if extra_vhea:
        errors.append(f"越界改动了 vhea 字段：{', '.join(extra_vhea)}")

    allowed_os2 = set(merged.os2_fields) | ({"usFirstCharIndex", "usLastCharIndex"} if "OS/2" in merged.tables else set())
    extra_os2 = sorted(set(diff["changed_os2_fields"]) - allowed_os2)
    if extra_os2:
        errors.append(f"越界改动了 OS/2 字段：{', '.join(extra_os2)}")

    allowed_head = (
        set(merged.head_fields)
        | {"checkSumAdjustment"}
        | ({"xMin", "yMin", "xMax", "yMax"} if merged.allow_new_glyphs else set())
    )
    extra_head = sorted(set(diff["changed_head_fields"]) - allowed_head)
    if extra_head:
        errors.append(f"越界改动了 head 字段：{', '.join(extra_head)}")

    # 8. 修字台严禁修改 cmap 码位映射
    if diff["changed_cmap_cps"]:
        errors.append(f"修字台禁止修改 cmap（检测到 {len(diff['changed_cmap_cps'])} 个码位变化）")

    # 9. 新增字形声明与轮廓方向/宽度校验（按 GID 从 parsed_new 读取，兼容 post 3.0）
    added_gids = diff.get("added_gids") or []
    if diff["added_glyphs"] or added_gids:
        if not merged.allow_new_glyphs:
            errors.append(f"当前启用项未声明新增字形，却新增了 {len(diff['added_glyphs'])} 个字形")
        else:
            parsed_order = parsed_new.getGlyphOrder()
            for gid in added_gids:
                if 0 <= gid < len(parsed_order):
                    outline_errs = check_new_glyph_outline(parsed_new, parsed_order[gid])
                    errors.extend(outline_errs)

    # 10. SFNT 校验和检查
    if not diff.get("sfnt_checksum_ok", False):
        errors.append("SFNT 全表校验和（0xb1b0afba）或 head.checkSumAdjustment 校验失败")

    passed = len(errors) == 0
    return {
        "passed": passed,
        "errors": errors,
        "diff": diff,
        "summary": (
            f"改动范围核验通过（新增 {len(diff['added_glyphs'])} 字形，修改 {len(diff['modified_glyphs'])} 原字形）"
            if passed
            else f"改动范围核验未通过（{len(errors)} 项越界或错误）"
        ),
    }
