"""
修字台修改项统一接口与数据模型（repair/base）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pathops
from fontTools.ttLib import TTFont


@dataclass
class Finding:
    """单个修改项的体检诊断结果。"""
    need_fix: bool
    already_exists: bool
    count: int
    summary: str
    affected_chars: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "need_fix": self.need_fix,
            "already_exists": self.already_exists,
            "count": self.count,
            "summary": self.summary,
            "affected_chars": self.affected_chars,
            "extra": self.extra,
        }


@dataclass
class Footprint:
    """修改项声明的允许改动范围（用于第八节改动范围核验）。"""
    tables: set[str] = field(default_factory=set)
    may_add_tables: set[str] = field(default_factory=set)
    may_remove_tables: set[str] = field(default_factory=set)
    hhea_fields: set[str] = field(default_factory=set)
    vhea_fields: set[str] = field(default_factory=set)
    os2_fields: set[str] = field(default_factory=set)
    head_fields: set[str] = field(default_factory=set)
    modified_glyphs: set[str] = field(default_factory=set)
    allow_all_vmtx_tsb: bool = False
    allowed_vmtx_tsb_glyphs: set[str] = field(default_factory=set)
    allowed_vmtx_adv_glyphs: set[str] = field(default_factory=set)
    allowed_hmtx_glyphs: set[str] = field(default_factory=set)
    allow_new_glyphs: bool = False
    allow_rename: bool = False
    drop_ja_names: bool = False

    def merge(self, other: "Footprint") -> None:
        self.tables |= other.tables
        self.may_add_tables |= other.may_add_tables
        self.may_remove_tables |= other.may_remove_tables
        self.hhea_fields |= other.hhea_fields
        self.vhea_fields |= other.vhea_fields
        self.os2_fields |= other.os2_fields
        self.head_fields |= other.head_fields
        self.modified_glyphs |= other.modified_glyphs
        self.allow_all_vmtx_tsb = self.allow_all_vmtx_tsb or other.allow_all_vmtx_tsb
        self.allowed_vmtx_tsb_glyphs |= other.allowed_vmtx_tsb_glyphs
        self.allowed_vmtx_adv_glyphs |= other.allowed_vmtx_adv_glyphs
        self.allowed_hmtx_glyphs |= other.allowed_hmtx_glyphs
        self.allow_new_glyphs = self.allow_new_glyphs or other.allow_new_glyphs
        self.allow_rename = self.allow_rename or other.allow_rename
        self.drop_ja_names = self.drop_ja_names or other.drop_ja_names


@dataclass
class RepairContext:
    """一次修字构建流水线的共享上下文（仅单次构建生命周期内有效）。"""
    profile: str
    vert_origin_y: float
    vert_origin_info: dict[str, Any]
    ruler: dict[str, Any]
    tolerance_1000: int
    # GSUB 6 个有序阶段（严格按设计稿第六节顺序编译）
    vert_map: dict[str, str] = field(default_factory=dict)                  # 1. vert/vrt2
    wave_liga_map: dict[tuple[str, ...], str] = field(default_factory=dict) # 2. 波浪连字 liga+dlig
    fallback_vert_map: dict[str, str] = field(default_factory=dict)         # 3. 兜底 vert
    slant_map: dict[str, str] = field(default_factory=dict)                 # 4. salt + ss01 + aalt
    dlig_also_liga_map: dict[tuple[str, ...], str] = field(default_factory=dict) # 5a. 同时挂入 liga+dlig 的连字
    dlig_map: dict[tuple[str, ...], str] = field(default_factory=dict)      # 5b. ！？与斜叹号/长线 dlig
    # GPOS 3 个增量映射
    vpal_map: dict[str, tuple[int, int]] = field(default_factory=dict)
    vhal_map: dict[str, tuple[int, int]] = field(default_factory=dict)
    vkrn_pairs: dict[tuple[str, str], int] = field(default_factory=dict)
    # 供后续项消费的中间结果及性能/语义缓存（P8 & B2）
    slant_exclaim_glyph: str | None = None
    slant_exclaim_path: pathops.Path | None = None
    added_glyphs: list[str] = field(default_factory=list)
    added_glyph_meta: list[dict[str, str]] = field(default_factory=list)
    item_notes: dict[str, dict[str, Any]] = field(default_factory=dict)
    font_cache: dict[str, Any] = field(default_factory=dict)


class RepairItem:
    """所有修字台修改项的统一基类。"""
    id: str = ""
    group: str = ""
    title: str = ""
    what: str = ""
    why: str = ""
    risk: str = "低"
    stage: str = "glyph"       # O5: "glyph"（字形/OT 映射收集）或 "post_ot"（OpenType 写入后收尾）
    sample_text: str = ""      # U7: 最能体现本项效果的预览示例句
    modifies_original_outlines: bool = False
    requires: tuple[str, ...] = ()
    defaults: dict[str, dict[str, Any]] = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        raise NotImplementedError

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        return Footprint()

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        raise NotImplementedError

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 与原字体一致 ✓"
        return "已应用"
