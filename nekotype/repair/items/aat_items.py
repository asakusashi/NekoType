"""
Apple AAT 互斥表清理修改项：
- ot.drop_aat: 移除旧版 Apple AAT 变形表（mort / morx），避免 macOS 优先走 AAT 而忽略新建的 GSUB 规则
"""

from __future__ import annotations

from typing import Any

from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem

AAT_MUTEX_TABLES = ("mort", "morx")


class OtDropAatItem(RepairItem):
    id = "ot.drop_aat"
    group = "竖排排版"
    title = "清理互斥 Apple AAT 表（mort / morx）"
    what = "移除旧版 Apple AAT 变形表（mort / morx），避免 macOS 优先走 AAT 而忽略新建的 GSUB 规则"
    why = "字体同时存在 morx/mort 与 GSUB 时，macOS CoreText 与部分应用会优先走 AAT 并忽略 vert/liga/dlig"
    risk = "低"
    stage = "post_ot"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        found = [t for t in AAT_MUTEX_TABLES if t in font]
        return Finding(
            need_fix=len(found) > 0,
            already_exists=len(found) == 0,
            count=len(found),
            summary=(
                f"检测到 Apple AAT 表（{'、'.join(found)}），可能覆盖新建的 GSUB vert/连字规则"
                if found
                else "不含互斥 Apple AAT 表（mort / morx）"
            ),
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        return Footprint(may_remove_tables={t for t in AAT_MUTEX_TABLES if t in font})

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        removed: list[str] = []
        for tag in AAT_MUTEX_TABLES:
            if tag in font:
                del font[tag]
                removed.append(tag)
        ctx.item_notes[self.id] = {"removed": removed}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 保留原有 AAT 表 ✓"
        removed = ctx.item_notes.get(self.id, {}).get("removed", [])
        return f"已移除互斥 AAT 表：{'、'.join(removed)}" if removed else "原字体不含 mort / morx 表 ✓"
