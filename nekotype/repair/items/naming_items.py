"""
命名与版本控制修改项（5.5）：
- nm.rename:  独立命名导出 + 版本递增（避免悄悄修改原字体族名）
- nm.drop_ja: 删除日语 nameID（0x0411），避免与系统原字体在日文软件里冲突
"""

from __future__ import annotations

from typing import Any

from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.shared.naming import drop_japanese_names, get_font_basic_info, rename_font_for_export


class NmRenameItem(RepairItem):
    id = "nm.rename"
    group = "命名与版本控制"
    title = "独立命名导出与版本递增"
    what = "重写英文/中文家族名（加后缀、递增值版本号或自定义名）并更新 PS 名与 UniqueID"
    why = "防止修字版与原字体在系统中发生同名缓存冲突，清晰区分导出版本"
    risk = "低"
    stage = "post_ot"
    defaults = {
        "standard": {
            "enabled": False,
            "bump_mode": "minor",
            "custom_family": "",
            "include_credit": False,
            "drop_ja": True,
        },
        "handwriting": {
            "enabled": False,
            "bump_mode": "minor",
            "custom_family": "",
            "include_credit": False,
            "drop_ja": True,
        },
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        info = get_font_basic_info(font)
        fam = info.get("family") or "未知家族名"
        ver = info.get("font_revision") or "1.000"
        return Finding(
            need_fix=False,
            already_exists=True,
            count=0,
            summary=f"当前家族名：{fam}（版本 {ver}），按需开启避免与原字体同名冲突",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(
            tables={"name", "head"},
            head_fields={"fontRevision"},
            allow_rename=True,
            drop_ja_names=bool(cfg.get("drop_ja", True)),
        )
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        info = get_font_basic_info(font)
        base_family = info.get("family") or "NekoRepairFont"
        res = rename_font_for_export(
            font,
            base_family=base_family,
            bump_mode=str(cfg.get("bump_mode", "minor")),
            custom_family=str(cfg.get("custom_family", "")),
            include_credit=bool(cfg.get("include_credit", False)),
            drop_ja=bool(cfg.get("drop_ja", True)),
        )
        ctx.item_notes[self.id] = res

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 字体名与版本号与原字体一致 ✓"
        note = ctx.item_notes.get(self.id, {})
        fam = note.get("family", "")
        ver = note.get("font_revision", "")
        return f"name/head：已重命名为「{fam}」v{ver}" if fam else "已完成命名更新"


class NmDropJaItem(RepairItem):
    id = "nm.drop_ja"
    group = "命名与版本控制"
    title = "删除日语 nameID（0x0411）"
    what = "移除 name 表中 langID = 0x0411 的日语名称记录"
    why = "某些中文/日文系统字体冲突源自双语 name 表残留日语名称"
    risk = "低"
    stage = "post_ot"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cnt = 0
        if "name" in font:
            cnt = sum(1 for r in font["name"].names if r.langID == 0x0411)
        return Finding(
            need_fix=cnt > 0,
            already_exists=cnt == 0,
            count=cnt,
            summary=f"发现 {cnt} 条日语名称记录（0x0411）" if cnt > 0 else "无日语名称记录（0x0411）",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        return Footprint(tables={"name"}, drop_ja_names=True)

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        removed = drop_japanese_names(font)
        ctx.item_notes[self.id] = {"removed": removed}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 日语 nameID 未删 ✓"
        removed = ctx.item_notes.get(self.id, {}).get("removed", 0)
        return f"name：已清理 {removed} 条日语名称记录（0x0411）" if removed else "原字体不含日语 nameID ✓"
