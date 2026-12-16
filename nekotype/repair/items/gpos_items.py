"""
竖排排版 GPOS 修改项（5.2）：
- gp.vpal: 竖排松紧（按墨迹上下留白比例收紧，保留至少 5.5% 呼吸间隙）
- gp.vhal: 标点半宽（去掉半格空白）
- gp.vkrn: 连续标点紧排（按标点组合分组开关）
"""

from __future__ import annotations

from typing import Any

from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.repair.items.vmetrics_items import _fast_scan_glyf_bboxes
from nekotype.repair.ot_merge import count_feature_entries, get_feature_tags
from nekotype.shared.glyph_ops import get_glyph_bounds

TOP_OCCUPIED_CHARS = "、。，．」』）》〉】〕〗｝］”’"
BOTTOM_OCCUPIED_CHARS = "「『（《〈【〔〖｛［“‘"
MID_PUNCT_CHARS = "！？：；・"

VKRN_GROUPS: dict[str, str] = {
    "top_top": "闭括号/句读连用（」。 / 。」 等）",
    "top_bot": "闭开括号相接（」「 / ）（ 等）",
    "top_mid": "句读后接居中标点（。！ / 」？ 等）",
    "mid_top": "居中标点接闭括号（！」 / ？」 等）",
    "bot_bot": "双开括号连用（「（ / 『「 等）",
}


class GpVpalItem(RepairItem):
    id = "gp.vpal"
    group = "竖排排版"
    title = "竖排松紧（vpal）"
    what = "在 GPOS 新增 vpal，按汉字和假名的上下留白适当收紧竖排行间距（保留 ≥5.5% 呼吸间隙）"
    why = "手写字体高矮起伏大，直接按整格排版会显得竖排松散"
    risk = "低"
    sample_text = "春风吹过大小高低错落文字"
    defaults = {
        "standard": {"enabled": False, "strength": 0.0},
        "handwriting": {"enabled": False, "strength": 0.25},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        tags = get_feature_tags(font, "GPOS")
        has_vpal = "vpal" in tags
        cnt = count_feature_entries(font, "GPOS", "vpal") if has_vpal else 0
        return Finding(
            need_fix=not has_vpal,
            already_exists=has_vpal,
            count=cnt,
            summary=f"字体已有 vpal（{cnt} 条），不建议覆盖" if has_vpal else "字体尚未包含 vpal",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GPOS"})
        if "GPOS" not in font:
            fp.may_add_tables.add("GPOS")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        strength = float(cfg.get("strength", 0.25))
        if strength <= 0.01:
            return
        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        cmap = font.getBestCmap() or {}
        vm = font["vmtx"].metrics if "vmtx" in font else {}
        min_pad = 0.055 * upem
        max_trim_side = 0.22 * upem

        bboxes = ctx.font_cache.get("glyf_bboxes")
        if bboxes is None:
            bboxes = _fast_scan_glyf_bboxes(font)
            ctx.font_cache["glyf_bboxes"] = bboxes

        for cp, gn in cmap.items():
            is_cjk_or_kana = (
                0x3040 <= cp <= 0x30FF
                or 0x3400 <= cp <= 0x4DBF
                or 0x4E00 <= cp <= 0x9FFF
                or 0xF900 <= cp <= 0xFAFF
            )
            if not is_cjk_or_kana:
                continue
            target_g = ctx.vert_map.get(gn, gn)
            b = bboxes.get(target_g) if target_g in bboxes else get_glyph_bounds(font, target_g)
            if not b:
                continue
            y_min, y_max = b[1], b[3]
            if (y_max - y_min) < 0.18 * upem:
                continue
            v_adv = float(vm.get(target_g, (int(upem), 0))[0])
            if v_adv < 0.8 * upem:
                continue
            top_gap = max(0.0, ctx.vert_origin_y - y_max - min_pad)
            bot_gap = max(0.0, y_min - em_bottom - min_pad)
            trim_top = min(max_trim_side, top_gap * strength * 0.72)
            trim_bot = min(max_trim_side, bot_gap * strength * 0.72)
            yp = int(round(trim_top))
            ya = -int(round(trim_top + trim_bot))
            if abs(ya) >= 8:
                ctx.vpal_map[target_g] = (yp, ya)

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · GPOS 与原字体一致 ✓"
        return f"GPOS vpal：增量新增 {len(ctx.vpal_map)} 个字形的竖排松紧调整"


class GpVhalItem(RepairItem):
    id = "gp.vhal"
    group = "竖排排版"
    title = "标点半宽（vhal）"
    what = "在 GPOS 新增 vhal，去掉「。」「」」等只占半格标点的多余空白"
    why = "日漫竖排中句读和括号通常占半格，不缩减留白会导致标点间距过大"
    risk = "低"
    requires = ("pu.v_wire", "pu.v_gen")
    sample_text = "「你好，世界。」"
    defaults = {
        "standard": {"enabled": False, "strength": 0.70},
        "handwriting": {"enabled": False, "strength": 0.55},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        tags = get_feature_tags(font, "GPOS")
        has_vhal = "vhal" in tags
        cnt = count_feature_entries(font, "GPOS", "vhal") if has_vhal else 0
        return Finding(
            need_fix=not has_vhal,
            already_exists=has_vhal,
            count=cnt,
            summary=f"字体已有 vhal（{cnt} 条），不建议覆盖" if has_vhal else "字体尚未包含 vhal",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GPOS"})
        if "GPOS" not in font:
            fp.may_add_tables.add("GPOS")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        sq = float(cfg.get("strength", 0.70))
        if sq <= 0.01:
            return
        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        cmap = font.getBestCmap() or {}
        half_trim = int(round(0.46 * upem * sq))

        def resolve(chars: str) -> list[str]:
            seen: set[str] = set()
            out: list[str] = []
            for ch in chars:
                g = cmap.get(ord(ch))
                if not g:
                    continue
                vg = ctx.fallback_vert_map.get(g) or ctx.vert_map.get(g) or g
                if vg not in seen:
                    seen.add(vg)
                    out.append(vg)
            return out

        for g in resolve(TOP_OCCUPIED_CHARS):
            b = get_glyph_bounds(font, g)
            if b:
                free_bot = max(0.0, b[1] - em_bottom - 0.06 * upem)
                t = int(round(min(free_bot, half_trim)))
                if t >= 20:
                    ctx.vhal_map[g] = (0, -t)

        for g in resolve(BOTTOM_OCCUPIED_CHARS):
            b = get_glyph_bounds(font, g)
            if b:
                free_top = max(0.0, ctx.vert_origin_y - b[3] - 0.06 * upem)
                t = int(round(min(free_top, half_trim)))
                if t >= 20:
                    ctx.vhal_map[g] = (t, -t)

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · GPOS vhal 与原字体一致 ✓"
        return f"GPOS vhal：增量新增 {len(ctx.vhal_map)} 个竖排标点的半宽规则"


class GpVkrnItem(RepairItem):
    id = "gp.vkrn"
    group = "竖排排版"
    title = "连续标点紧排（vkrn）"
    what = "在 GPOS 新增 vkrn，对连续出现的括号/句读/感叹号组合收紧字距"
    why = "漫画对白常见「」。」「！」」「」「」等组合，紧排后气泡更紧凑自然"
    risk = "低"
    requires = ("gp.vhal",)
    sample_text = "「」。」「！」『』"
    defaults = {
        "standard": {
            "enabled": False,
            "strength": 0.70,
            "groups": {k: True for k in VKRN_GROUPS},
        },
        "handwriting": {
            "enabled": False,
            "strength": 0.55,
            "groups": {k: True for k in VKRN_GROUPS},
        },
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        tags = get_feature_tags(font, "GPOS")
        has_vkrn = "vkrn" in tags
        cnt = count_feature_entries(font, "GPOS", "vkrn") if has_vkrn else 0
        return Finding(
            need_fix=not has_vkrn,
            already_exists=has_vkrn,
            count=cnt,
            summary=f"字体已有 vkrn（{cnt} 对）" if has_vkrn else "字体尚未包含 vkrn 连续标点紧排",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GPOS"})
        if "GPOS" not in font:
            fp.may_add_tables.add("GPOS")
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        sq = float(cfg.get("strength", 0.70))
        if sq <= 0.01:
            return
        groups_cfg: dict[str, bool] = cfg.get("groups", {}) or {}
        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        cmap = font.getBestCmap() or {}
        gentle_trim = int(round(0.28 * upem * sq))

        def resolve(chars: str) -> list[str]:
            seen: set[str] = set()
            out: list[str] = []
            for ch in chars:
                g = cmap.get(ord(ch))
                if not g:
                    continue
                vg = ctx.fallback_vert_map.get(g) or ctx.vert_map.get(g) or g
                if vg not in seen:
                    seen.add(vg)
                    out.append(vg)
            return out

        top_gs = resolve(TOP_OCCUPIED_CHARS)
        bot_gs = resolve(BOTTOM_OCCUPIED_CHARS)
        mid_gs = resolve(MID_PUNCT_CHARS)

        for g1 in top_gs:
            t1 = -ctx.vhal_map[g1][1] if g1 in ctx.vhal_map else 0
            if t1 < 20:
                continue
            if groups_cfg.get("top_top", True):
                for g2 in top_gs:
                    ctx.vkrn_pairs[(g1, g2)] = -t1
            if groups_cfg.get("top_bot", True):
                for g2 in bot_gs:
                    t2 = -ctx.vhal_map[g2][1] if g2 in ctx.vhal_map else 0
                    ctx.vkrn_pairs[(g1, g2)] = -min(int(round(0.56 * upem * sq)), max(t1, int((t1 + t2) * 0.6)))
            if groups_cfg.get("top_mid", True):
                for g2 in mid_gs:
                    ctx.vkrn_pairs[(g1, g2)] = -min(t1, gentle_trim)

        if groups_cfg.get("mid_top", True):
            for g1 in mid_gs:
                b1 = get_glyph_bounds(font, g1)
                if not b1:
                    continue
                free_bot = max(0.0, b1[1] - em_bottom - 0.05 * upem)
                t = int(round(min(free_bot + 0.08 * upem * sq, gentle_trim)))
                if t >= 20:
                    for g2 in top_gs:
                        ctx.vkrn_pairs[(g1, g2)] = -t

        if groups_cfg.get("bot_bot", True):
            for g1 in bot_gs:
                for g2 in bot_gs:
                    t2 = -ctx.vhal_map[g2][1] if g2 in ctx.vhal_map else 0
                    if t2 >= 20:
                        ctx.vkrn_pairs[(g1, g2)] = -int(round(t2 * 0.65))

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · GPOS vkrn 与原字体一致 ✓"
        return f"GPOS vkrn：增量新增 {len(ctx.vkrn_pairs)} 对连续标点紧排"
