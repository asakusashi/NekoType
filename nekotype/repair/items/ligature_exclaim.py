"""！？连字组合、斜叹号替换与斜叹号连字修改项（O4 拆分）。"""

from __future__ import annotations

from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.repair.items.ligature_common import (
    ALL_EXCLAIM_COMBOS,
    DEFAULT_EXCLAIM_COMBOS,
    SLANT_ALL_EX_COMBOS,
    SLANT_MIXED_COMBOS,
    _build_exclaim_combo_path,
    _glyph_table_set,
    _set_v_advance,
)
from nekotype.repair.ot_merge import get_effective_vert_variants, read_ligature_map, read_single_subst_map
from nekotype.shared.glyph_ops import (
    get_path_bounds,
    glyph_to_path,
    rotate_path_rigid,
    unique_glyph_name,
    write_glyph_path,
)


class LgExclaimItem(RepairItem):
    id = "lg.exclaim"
    group = "连字与替代集"
    title = "！？连字组合（dlig）"
    what = "生成 ！！/！？/！！！ 等最多 15 组连字字形，写入 GSUB dlig，在全角格内横排并列"
    why = "日漫与轻小说常用连字感叹号/问号（竖排或横排并列），缺失时普通字体只能逐个堆叠"
    risk = "低"
    sample_text = "等等！！！！！什么！？！？"
    defaults = {
        "standard": {
            "enabled": False,
            "combos": list(DEFAULT_EXCLAIM_COMBOS),
            "compensate_stroke": True,
            "stroke_comp_factor": 0.35,
            "jitter": 0.0,
            "jitter_seed": 2026,
            "also_liga": False,
        },
        "handwriting": {
            "enabled": False,
            "combos": list(DEFAULT_EXCLAIM_COMBOS),
            "compensate_stroke": False,
            "stroke_comp_factor": 0.0,
            "jitter": 0.18,
            "jitter_seed": 2026,
            "also_liga": False,
        },
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        q_g = cmap.get(ord("？"))
        dlig = read_ligature_map(font, "dlig")
        liga = read_ligature_map(font, "liga")
        existing: list[str] = []
        if ex_g and q_g:
            for combo in ALL_EXCLAIM_COMBOS:
                seq = tuple(ex_g if ch == "！" else q_g for ch in combo)
                if seq in dlig or seq in liga:
                    existing.append(combo)
        if not ex_g:
            return Finding(False, False, 0, "字体缺少全角「！」，无法生成连字")
        missing = len(ALL_EXCLAIM_COMBOS) - len(existing)
        return Finding(
            need_fix=missing > 0,
            already_exists=len(existing) > 0,
            count=missing,
            summary=(
                f"已有 {len(existing)}/15 组连字（仅补充缺失项）"
                if existing and missing > 0
                else ("15 组 ！？ 连字均已存在" if missing == 0 else "尚未包含 ！？ dlig 连字")
            ),
            affected_chars=existing,
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "vmtx" not in font:
            fp.may_add_tables.update({"vmtx", "vhea"})
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        q_g = cmap.get(ord("？"))
        if not ex_g:
            ctx.item_notes[self.id] = {"generated": []}
            return
        ex_path = glyph_to_path(font, ex_g)
        q_path = glyph_to_path(font, q_g) if q_g else pathops.Path()
        if len(ex_path) == 0:
            ctx.item_notes[self.id] = {"generated": []}
            return

        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        combos = [c for c in (cfg.get("combos") or DEFAULT_EXCLAIM_COMBOS) if c in ALL_EXCLAIM_COMBOS]
        combos.sort(key=len, reverse=True)

        existing_dlig = read_ligature_map(font, "dlig")
        also_liga = bool(cfg.get("also_liga", False))
        existing_liga = read_ligature_map(font, "liga") if also_liga else {}
        target_map = ctx.dlig_also_liga_map if also_liga else ctx.dlig_map
        eff_vert = get_effective_vert_variants(font, ctx.vert_map)
        ex_variants = eff_vert.get(ex_g, [])
        q_variants = eff_vert.get(q_g, []) if q_g else []

        comp_stroke = bool(cfg.get("compensate_stroke", True))
        comp_factor = float(cfg.get("stroke_comp_factor", 0.35))
        jitter = float(cfg.get("jitter", 0.0))
        seed = int(cfg.get("jitter_seed", 2026))

        generated: list[str] = []
        skipped_existing: list[str] = []
        for idx, combo in enumerate(combos):
            if "？" in combo and not q_g:
                continue
            seq = tuple(ex_g if ch == "！" else (q_g or ex_g) for ch in combo)
            if seq in existing_dlig or seq in existing_liga or seq in ctx.dlig_map or seq in ctx.dlig_also_liga_map:
                skipped_existing.append(combo)
                continue
            merged, adv_w = _build_exclaim_combo_path(
                ex_path, q_path, combo, upem, em_bottom, comp_stroke, comp_factor, jitter, seed
            )
            if len(merged) == 0:
                continue
            gn = unique_glyph_name(font, f"nk_lig_{len(combo)}_{idx}")
            actual = write_glyph_path(font, gn, merged, donor_glyph_name=ex_g, advance_width=adv_w)
            _set_v_advance(font, actual, int(round(upem)), ctx.vert_origin_y)
            ctx.added_glyphs.append(actual)
            ctx.added_glyph_meta.append({"glyph": actual, "label": combo, "purpose": "！？连字"})
            target_map[seq] = actual

            # 同时读取既有 vert/vrt2 与本次新建的竖排变体，写入对应竖排序列
            ex_cands = [ex_g, *ex_variants]
            q_cands = [q_g or ex_g, *(q_variants if q_g else ex_variants)]
            for v_ex in ex_cands:
                for v_q in q_cands:
                    if v_ex == ex_g and v_q == (q_g or ex_g):
                        continue
                    v_seq = tuple(v_ex if ch == "！" else v_q for ch in combo)
                    if v_seq not in target_map:
                        target_map[v_seq] = actual
            generated.append(combo)

        ctx.item_notes[self.id] = {
            "generated": generated,
            "skipped_existing": skipped_existing,
            "also_liga": also_liga,
        }

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成 ！？ 连字 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        sk = note.get("skipped_existing", [])
        tags = "liga+dlig" if note.get("also_liga") else "dlig"
        parts = [f"GSUB {tags}：新增 {len(gen)} 组连字（{' '.join(gen[:6])}{'…' if len(gen) > 6 else ''}）"]
        if sk:
            parts.append(f"保留字体已有 {len(sk)} 组")
        return "；".join(parts)


class LgSlantItem(RepairItem):
    id = "lg.slant"
    group = "连字与替代集"
    title = "斜叹号替换（salt / ss01 / aalt）"
    what = "通过刚体旋转（非切变）生成倾斜约 12° 的「！」字形，同时挂入 salt、ss01、aalt"
    why = "漫画和现代排版常用微斜感叹号表达情绪张力；刚体旋转能完全保留手写笔画粗细"
    risk = "低"
    sample_text = "注意！怎么回事？！"
    defaults = {
        "standard": {"enabled": False, "slant_deg": 12.0},
        "handwriting": {"enabled": False, "slant_deg": 12.0},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        if not ex_g:
            return Finding(False, False, 0, "字体缺少全角「！」")
        ss01 = read_single_subst_map(font, "ss01")
        salt = read_single_subst_map(font, "salt")
        has = ex_g in ss01 or ex_g in salt
        return Finding(
            need_fix=not has,
            already_exists=has,
            count=0 if has else 1,
            summary="字体已包含斜叹号替换规则" if has else "可新增斜叹号替代表情字形（salt+ss01+aalt）",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        cmap = font.getBestCmap() or {}
        ex_g = cmap.get(ord("！"))
        if not ex_g:
            return
        ex_p = glyph_to_path(font, ex_g)
        eb = get_path_bounds(ex_p)
        if not eb:
            return
        slant_deg = float(cfg.get("slant_deg", 12.0))
        pivot = ((eb[0] + eb[2]) / 2.0, (eb[1] + eb[3]) / 2.0)
        slanted = rotate_path_rigid(ex_p, -slant_deg, pivot=pivot)
        upem = float(font["head"].unitsPerEm)
        ex_alt_gn = unique_glyph_name(font, "nk_exclam.slant")
        actual = write_glyph_path(font, ex_alt_gn, slanted, donor_glyph_name=ex_g, advance_width=int(round(upem)))
        _set_v_advance(font, actual, int(round(upem)), ctx.vert_origin_y)

        ctx.added_glyphs.append(actual)
        ctx.added_glyph_meta.append({"glyph": actual, "label": "！（斜）", "purpose": "salt/ss01 斜叹号"})
        ctx.slant_map[ex_g] = actual
        eff_vert = get_effective_vert_variants(font, ctx.vert_map)
        for ex_v in eff_vert.get(ex_g, []):
            ctx.slant_map[ex_v] = actual

        ctx.slant_exclaim_glyph = actual
        ctx.slant_exclaim_path = slanted
        ctx.item_notes[self.id] = {"glyph": actual, "slant_deg": slant_deg}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成斜叹号 ✓"
        note = ctx.item_notes.get(self.id, {})
        gn = note.get("glyph")
        deg = note.get("slant_deg", 12.0)
        return f"GSUB salt+ss01+aalt：已刚体旋转 {deg:g}° 生成斜叹号（{gn}）" if gn else "未生成斜叹号"


class LgSlantLigItem(RepairItem):
    id = "lg.slant_lig"
    group = "连字与替代集"
    title = "斜叹号连字组合（4 组全斜 + 9 组混排）"
    what = "生成 2~5 连斜叹号以及 9 组「斜 ！ + 正 ？」混排连字，挂载于第 ⑤ 步 dlig（索引高于斜叹号单字替换）"
    why = "开启 salt/ss01 后如果不提供斜叹号对应的连字，连打 ！ 会跳回正立连字或断开"
    risk = "低"
    requires = ("lg.slant", "lg.exclaim")
    sample_text = "啊！！真的吗！？！"
    defaults = {
        "standard": {"enabled": False, "also_liga": False},
        "handwriting": {"enabled": False, "also_liga": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        return Finding(
            need_fix=False,
            already_exists=False,
            count=13,
            summary="依赖斜叹号替换与 ！？ 连字，可生成 13 组斜叹号连字",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint(tables={"GSUB", "hmtx", "vmtx", "head"} | _glyph_table_set(font), allow_new_glyphs=True)
        if "GSUB" not in font:
            fp.may_add_tables.add("GSUB")
        if "head" in font:
            fp.head_fields.update({"xMin", "yMin", "xMax", "yMax"})
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if not ctx.slant_exclaim_glyph or ctx.slant_exclaim_path is None:
            ctx.item_notes[self.id] = {"generated": [], "reason": "未先生成斜叹号"}
            return
        cmap = font.getBestCmap() or {}
        q_g = cmap.get(ord("？"))
        q_path = glyph_to_path(font, q_g) if q_g else pathops.Path()
        ex_slant_g = ctx.slant_exclaim_glyph
        ex_slant_p = ctx.slant_exclaim_path

        upem = float(font["head"].unitsPerEm)
        em_bottom = ctx.vert_origin_y - upem
        is_hw = ctx.profile == "handwriting"
        comp_stroke = not is_hw
        comp_factor = 0.35 if comp_stroke else 0.0
        jitter = 0.14 if is_hw else 0.0

        targets = SLANT_ALL_EX_COMBOS + SLANT_MIXED_COMBOS
        targets.sort(key=len, reverse=True)
        eff_vert = get_effective_vert_variants(font, ctx.vert_map)
        q_variants = eff_vert.get(q_g, []) if q_g else []
        also_liga = bool(cfg.get("also_liga", False))
        target_map = ctx.dlig_also_liga_map if also_liga else ctx.dlig_map

        generated: list[str] = []
        for idx, combo in enumerate(targets):
            if "？" in combo and not q_g:
                continue
            merged, adv_w = _build_exclaim_combo_path(
                ex_slant_p, q_path, combo, upem, em_bottom, comp_stroke, comp_factor, jitter, 2026 + idx
            )
            if len(merged) == 0:
                continue
            gn = unique_glyph_name(font, f"nk_slig_{len(combo)}_{idx}")
            actual = write_glyph_path(font, gn, merged, donor_glyph_name=ex_slant_g, advance_width=adv_w)
            _set_v_advance(font, actual, int(round(upem)), ctx.vert_origin_y)
            ctx.added_glyphs.append(actual)
            ctx.added_glyph_meta.append({"glyph": actual, "label": combo, "purpose": "斜叹号连字"})

            seq = tuple(ex_slant_g if ch == "！" else (q_g or ex_slant_g) for ch in combo)
            target_map[seq] = actual
            if "？" in combo:
                for q_v in q_variants:
                    v_seq = tuple(ex_slant_g if ch == "！" else q_v for ch in combo)
                    target_map[v_seq] = actual
            generated.append(combo)

        ctx.item_notes[self.id] = {"generated": generated, "also_liga": also_liga}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 未生成斜叹号连字 ✓"
        note = ctx.item_notes.get(self.id, {})
        gen = note.get("generated", [])
        if not gen and note.get("reason"):
            return f"未生成（{note['reason']}）"
        tags = "liga+dlig" if note.get("also_liga") else "dlig"
        return f"GSUB {tags}：已构建 {len(gen)} 组斜叹号及混排连字"
