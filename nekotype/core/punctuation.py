"""
模块 2：日式标点校正与竖排 vert 映射（punctuation）
优先级严格遵循规范：
  1. 字体已有竖排形（原 vert 映射 或 U+FE10~FE4F 非空字形，排除中式偏右的 FE13~FE16）-> 直接接入 vert 并按容差校正位置
  2. 没有 -> 用本字体横排字形旋转 90° / 平移生成（手写模式不缩放、不改粗细）
  3. 手动九宫格覆盖（tl..br / orig / ruler）
支持：
  - “ ” ‘ ’ -> 〝 〟 开关（默认开启）
  - 小假名（ぁぃっゃ...）竖排右上微偏
  - 横排标点按神龙标尺与容差校正
  - 返回前端九宫格所需的原轮廓 / 目标轮廓 SVG 与偏差状态
"""

from __future__ import annotations

import math
from typing import Any

from fontTools.ttLib import TTFont

from nekotype.core.glyph_ops import (
    get_glyph_bounds,
    get_path_bounds,
    glyph_to_path,
    glyph_to_svg_d,
    path_to_svg_d,
    rotate_path_deg,
    translate_glyph_in_place,
    translate_path,
    unique_glyph_name,
    write_glyph_path,
)
from nekotype.core.ot_builder import read_single_subst_map
from nekotype.core.ruler import (
    get_ruler_size,
    get_target_center,
    nearest_grid_slot,
)

# 兼容按字形名查找已有竖排形（如 uni300C.vert）
VERT_NAME_SUFFIXES = (".vert", "_vert", ".vrt2")


def _find_existing_vert_glyph(
    font: TTFont,
    char: str,
    base_glyph: str,
    meta: dict[str, Any],
    orig_vert_map: dict[str, str],
    quotes_to_prime: bool,
) -> tuple[str | None, str]:
    """
    查找字体中已有的合适竖排字形，返回 (glyph_name, source_tag)。
    source_tag: 'orig_vert' | 'fe_form' | 'prime_quote' | 'named_vert' | 'none'
    """
    cmap = font.getBestCmap() or {}
    v_action = meta.get("v_action", "keep")

    # 弯引号 -> 〝 〟（U+301D / U+301F）
    if v_action == "quote_to_prime":
        if quotes_to_prime:
            for cp in meta.get("fe_cps", []):
                g = cmap.get(cp)
                if g and get_glyph_bounds(font, g):
                    return g, "prime_quote"
        if base_glyph in orig_vert_map:
            vg = orig_vert_map[base_glyph]
            if get_glyph_bounds(font, vg):
                return vg, "orig_vert"
        return None, "none"

    # 日式规范 keep（！？：；・）：不接中式偏右 FE13..FE16
    if v_action == "keep":
        return None, "none"

    # 1. 原 vert 映射
    if base_glyph in orig_vert_map:
        vg = orig_vert_map[base_glyph]
        if get_glyph_bounds(font, vg):
            return vg, "orig_vert"

    # 2. U+FE10..FE4F 竖排呈现形式
    for cp in meta.get("fe_cps", []):
        g = cmap.get(cp)
        if g and get_glyph_bounds(font, g):
            return g, "fe_form"

    # 3. 同名 .vert 后缀字形
    order_set = set(font.getGlyphOrder())
    for suf in VERT_NAME_SUFFIXES:
        cand = f"{base_glyph}{suf}"
        if cand in order_set and get_glyph_bounds(font, cand):
            return cand, "named_vert"

    return None, "none"


def apply_punctuation(
    font: TTFont,
    ruler: dict[str, Any],
    cfg: dict[str, Any],
    tolerance_1000: int,
    vert_origin_y: float,
    profile: str = "standard",
) -> tuple[dict[str, str], dict[str, Any]]:
    """
    在工作副本 font 上应用横排与竖排标点修复，返回 (merged_vert_map, summary)。
    """
    orig_vert_map = read_single_subst_map(font, "vert")
    vert_map = dict(orig_vert_map)

    if not cfg.get("enabled", True):
        return vert_map, {"applied": False, "h_moved": 0, "v_wired": 0, "v_generated": 0, "kana_wired": 0}

    upem = float(font["head"].unitsPerEm)
    tol = tolerance_1000 * (upem / 1000.0)
    em_bottom = vert_origin_y - upem
    cmap = font.getBestCmap() or {}
    h_overrides: dict[str, str] = cfg.get("h_overrides", {}) or {}
    v_overrides: dict[str, str] = cfg.get("v_overrides", {}) or {}
    h_rotations: dict[str, int] = cfg.get("h_rotations", {}) or {}
    v_rotations: dict[str, int] = cfg.get("v_rotations", {}) or {}
    quotes_to_prime = bool(cfg.get("quotes_to_double_prime", True))
    rotate_colon = bool(cfg.get("rotate_colon_vert", False))

    h_moved = 0
    v_wired = 0
    v_generated = 0
    v_adjusted = 0
    kana_wired = 0
    # 避免同一个基础字形被多个码位（如 — 与 ―，或 ～ 与 〜）重复平移
    translated_h_glyphs: set[str] = set()
    processed_v_base: set[str] = set()
    # 克隆过的竖排字形映射（不直接破坏用户可能单独使用的 U+FE41 等原码位位置，若需平移则克隆）
    punct_entries = ruler.get("punctuation", {})

    # 先缓存每个标点修改前的横排路径（用于生成竖排形，免受横排平移影响）
    raw_h_paths = {}
    for ch in punct_entries:
        g = cmap.get(ord(ch))
        if g and g not in raw_h_paths:
            raw_h_paths[g] = glyph_to_path(font, g)

    # ---------- 1. 横排标点校正 ----------
    if cfg.get("fix_horizontal", True):
        for ch, meta in punct_entries.items():
            g = cmap.get(ord(ch))
            if not g or g in translated_h_glyphs:
                continue
            override = h_overrides.get(ch)
            rot = int(h_rotations.get(ch, 0) or 0) % 360
            if override == "orig" and rot == 0:
                continue
            # 弯引号横排通常是比例半角，除非用户手动指定九宫格或旋转否则不乱移
            aw = font["hmtx"].metrics[g][0]
            if meta.get("group") in ("quote_open", "quote_close") and not override and rot == 0:
                continue
            if aw < 0.78 * upem and not override and rot == 0:
                continue

            b = get_glyph_bounds(font, g)
            if not b:
                continue
            cur_cx = (b[0] + b[2]) / 2.0
            cur_cy = (b[1] + b[3]) / 2.0
            if rot != 0:
                p = glyph_to_path(font, g)
                p = rotate_path_deg(p, -float(rot), pivot=(cur_cx, cur_cy))
                if override != "orig":
                    tgt = get_target_center(ruler, ch, "h", slot_override=override)
                    if tgt is not None:
                        nb = get_path_bounds(p) or b
                        ncx = (nb[0] + nb[2]) / 2.0
                        ncy = (nb[1] + nb[3]) / 2.0
                        dx = tgt[0] * upem - ncx
                        dy = (em_bottom + tgt[1] * upem) - ncy
                        if override in ("tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br") or math.hypot(dx, dy) > tol:
                            p = translate_path(p, dx, dy)
                write_glyph_path(
                    font,
                    g,
                    p,
                    advance_width=aw,
                    vert_advance=int(round(upem)),
                    vert_origin_y=vert_origin_y,
                )
                translated_h_glyphs.add(g)
                h_moved += 1
                continue

            tgt = get_target_center(ruler, ch, "h", slot_override=override)
            if tgt is None:
                continue
            tgt_cx = tgt[0] * upem
            tgt_cy = em_bottom + tgt[1] * upem
            dx = tgt_cx - cur_cx
            dy = tgt_cy - cur_cy
            dist = math.hypot(dx, dy)
            # 手动覆盖无视容差；自动模式仅当超出容差时平移
            if override in ("tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br") or dist > tol:
                translate_glyph_in_place(font, g, dx, dy)
                translated_h_glyphs.add(g)
                h_moved += 1

    # ---------- 2. 竖排标点 vert ----------
    if cfg.get("fix_vertical", True):
        wire_existing = bool(cfg.get("wire_existing_vert", True))
        gen_missing = bool(cfg.get("generate_missing_vert", True))

        for ch, meta in punct_entries.items():
            g = cmap.get(ord(ch))
            if not g or g in processed_v_base:
                continue
            processed_v_base.add(g)
            override = v_overrides.get(ch)
            rot = int(v_rotations.get(ch, 0) or 0) % 360
            if override == "orig" and rot == 0:
                continue

            eff_meta = dict(meta)
            if rotate_colon and ch in ("：", "；"):
                eff_meta["v_action"] = "rotate90"
            v_action = eff_meta.get("v_action", "keep")

            # 情况 A：keep（！？：；・，日式竖排默认不旋转居中；若手动旋转则绕中心转）
            if v_action == "keep":
                # 若原字体把 ： 映射到了旋转字形，按日式规范解除
                if g in vert_map and not rotate_colon and ch in ("！", "？", "：", "；", "・", "·"):
                    vert_map.pop(g, None)
                tgt = get_target_center(ruler, ch, "v", slot_override=override)
                b = get_glyph_bounds(font, g)
                if not b:
                    continue
                cur_cx = (b[0] + b[2]) / 2.0
                cur_cy = (b[1] + b[3]) / 2.0
                dx = (tgt[0] * upem - cur_cx) if (tgt is not None and override != "orig") else 0.0
                dy = ((em_bottom + tgt[1] * upem) - cur_cy) if (tgt is not None and override != "orig") else 0.0
                dist = math.hypot(dx, dy)
                if rot != 0 or (override and override != "ruler" and override != "orig") or (override != "orig" and dist > tol):
                    new_p = glyph_to_path(font, g)
                    if rot != 0:
                        new_p = rotate_path_deg(new_p, -float(rot), pivot=(cur_cx, cur_cy))
                    if tgt is not None and override != "orig" and ((override and override != "ruler") or dist > tol):
                        nb = get_path_bounds(new_p) or b
                        ncx = (nb[0] + nb[2]) / 2.0
                        ncy = (nb[1] + nb[3]) / 2.0
                        new_p = translate_path(new_p, tgt[0] * upem - ncx, (em_bottom + tgt[1] * upem) - ncy)
                    dst = unique_glyph_name(font, f"nk_u{ord(ch):04X}.vert")
                    write_glyph_path(
                        font,
                        dst,
                        new_p,
                        advance_width=int(round(upem)),
                        vert_advance=int(round(upem)),
                        vert_origin_y=vert_origin_y,
                    )
                    vert_map[g] = dst
                    v_generated += 1
                continue

            # 情况 B：优先查找字体已有竖排形
            existing_vg = None
            src_tag = "none"
            if wire_existing:
                existing_vg, src_tag = _find_existing_vert_glyph(
                    font, ch, g, eff_meta, orig_vert_map, quotes_to_prime
                )

            tgt = get_target_center(ruler, ch, "v", slot_override=override)

            if existing_vg is not None:
                eb = get_glyph_bounds(font, existing_vg)
                need_shift = False
                dx = dy = 0.0
                if eb and tgt is not None and override != "orig":
                    cur_cx = (eb[0] + eb[2]) / 2.0
                    cur_cy = (eb[1] + eb[3]) / 2.0
                    dx = tgt[0] * upem - cur_cx
                    dy = (em_bottom + tgt[1] * upem) - cur_cy
                    dist = math.hypot(dx, dy)
                    if (override and override != "ruler") or dist > tol:
                        need_shift = True

                if need_shift or rot != 0:
                    p = glyph_to_path(font, existing_vg)
                    if rot != 0 and eb:
                        ecx = (eb[0] + eb[2]) / 2.0
                        ecy = (eb[1] + eb[3]) / 2.0
                        p = rotate_path_deg(p, -float(rot), pivot=(ecx, ecy))
                    if need_shift and tgt is not None:
                        nb = get_path_bounds(p) or eb
                        if nb:
                            ncx = (nb[0] + nb[2]) / 2.0
                            ncy = (nb[1] + nb[3]) / 2.0
                            p = translate_path(p, tgt[0] * upem - ncx, (em_bottom + tgt[1] * upem) - ncy)
                    dst = unique_glyph_name(font, f"nk_u{ord(ch):04X}.vert")
                    write_glyph_path(
                        font,
                        dst,
                        p,
                        advance_width=int(round(upem)),
                        vert_advance=int(round(upem)),
                        vert_origin_y=vert_origin_y,
                    )
                    vert_map[g] = dst
                    v_adjusted += 1
                else:
                    vert_map[g] = existing_vg
                v_wired += 1
                continue

            # 情况 C：缺失则用本字体自己的横排字形旋转/平移生成
            if not gen_missing and rot == 0:
                continue
            src_p = raw_h_paths.get(g)
            if src_p is None or len(src_p) == 0:
                continue
            sb = get_path_bounds(src_p)
            if not sb:
                continue
            scx = (sb[0] + sb[2]) / 2.0
            scy = (sb[1] + sb[3]) / 2.0

            if v_action == "rotate90":
                # 顺时针旋转 90°（-90 deg CCW）
                new_p = rotate_path_deg(src_p, -90.0, pivot=(scx, scy))
            elif v_action == "quote_to_prime":
                # 没有 〝 〟 时，保留原引号旋转/移至角落
                if quotes_to_prime:
                    new_p = rotate_path_deg(src_p, -90.0, pivot=(scx, scy))
                else:
                    new_p = translate_path(src_p, 0.0, 0.0)
            else:
                # translate（句读点 、。，． 直接平移至右上）
                new_p = translate_path(src_p, 0.0, 0.0)

            if rot != 0:
                rb = get_path_bounds(new_p) or sb
                rcx = (rb[0] + rb[2]) / 2.0
                rcy = (rb[1] + rb[3]) / 2.0
                new_p = rotate_path_deg(new_p, -float(rot), pivot=(rcx, rcy))

            nb = get_path_bounds(new_p)
            if nb and tgt is not None and override != "orig":
                ncx = (nb[0] + nb[2]) / 2.0
                ncy = (nb[1] + nb[3]) / 2.0
                dx = tgt[0] * upem - ncx
                dy = (em_bottom + tgt[1] * upem) - ncy
                new_p = translate_path(new_p, dx, dy)

            dst = unique_glyph_name(font, f"nk_u{ord(ch):04X}.vert")
            write_glyph_path(
                font,
                dst,
                new_p,
                advance_width=int(round(upem)),
                vert_advance=int(round(upem)),
                vert_origin_y=vert_origin_y,
            )
            vert_map[g] = dst
            v_generated += 1

        # ---------- 3. 小假名竖排右上微偏 ----------
        if cfg.get("small_kana_vert", True):
            sk_data = ruler.get("small_kana", {})
            avg_shift = ruler.get("small_kana_avg_shift", {"dx": 0.098, "dy": 0.095})
            for ch, sk_info in sk_data.items():
                g = cmap.get(ord(ch))
                if not g or g in orig_vert_map:
                    continue
                b = get_glyph_bounds(font, g)
                if not b:
                    continue
                # 使用标尺记录的相对偏移量（限制在合理范围内，避免出格）
                sdx = float(sk_info.get("dx", avg_shift["dx"])) * upem
                sdy = float(sk_info.get("dy", avg_shift["dy"])) * upem
                # 防止移出字身框
                max_dx = max(0.0, upem * 0.96 - b[2])
                max_dy = max(0.0, (vert_origin_y - upem * 0.04) - b[3])
                sdx = min(max(sdx, 0.0), max_dx)
                sdy = min(max(sdy, 0.0), max_dy)
                if math.hypot(sdx, sdy) < 12.0 * (upem / 1000.0):
                    continue
                p = translate_path(glyph_to_path(font, g), sdx, sdy)
                dst = unique_glyph_name(font, f"nk_u{ord(ch):04X}.vert")
                write_glyph_path(
                    font,
                    dst,
                    p,
                    advance_width=int(round(upem)),
                    vert_advance=int(round(upem)),
                    vert_origin_y=vert_origin_y,
                )
                vert_map[g] = dst
                kana_wired += 1

    return vert_map, {
        "applied": True,
        "h_moved": h_moved,
        "v_wired": v_wired,
        "v_adjusted": v_adjusted,
        "v_generated": v_generated,
        "kana_wired": kana_wired,
    }


def build_punctuation_grid_data(
    orig_font: TTFont,
    mod_font: TTFont,
    ruler: dict[str, Any],
    recipe: dict[str, Any],
    vert_origin_y: float,
    mode: str = "v",
) -> dict[str, Any]:
    """
    为前端「标点九宫格」生成每个标点的原轮廓 SVG、修改后轮廓 SVG、
    偏差距离、状态（ok/warn/error/generated/missing）、当前选中槽位与尺寸提示。
    """
    upem = float(orig_font["head"].unitsPerEm)
    em_bottom = vert_origin_y - upem
    tol_1000 = int(recipe.get("tolerance", 20))
    tol = tol_1000 * (upem / 1000.0)
    profile = recipe.get("profile", "standard")
    pcfg = recipe.get("punctuation", {})
    overrides = pcfg.get("v_overrides" if mode == "v" else "h_overrides", {}) or {}
    rotations = pcfg.get("v_rotations" if mode == "v" else "h_rotations", {}) or {}
    quotes_to_prime = bool(pcfg.get("quotes_to_double_prime", True))

    cmap_o = orig_font.getBestCmap() or {}
    cmap_m = mod_font.getBestCmap() or {}
    orig_vert = read_single_subst_map(orig_font, "vert")
    mod_vert = read_single_subst_map(mod_font, "vert")

    cards: list[dict[str, Any]] = []
    for ch, meta in ruler.get("punctuation", {}).items():
        og = cmap_o.get(ord(ch))
        if not og:
            cards.append({
                "char": ch,
                "cp": meta.get("cp", f"U+{ord(ch):04X}"),
                "group": meta.get("group", "other"),
                "present": False,
                "status": "missing",
            })
            continue

        override = overrides.get(ch, "ruler")
        tgt = get_target_center(ruler, ch, mode, slot_override=None if override == "ruler" else override)
        ruler_tgt = get_target_center(ruler, ch, mode, slot_override=None)

        if mode == "h":
            orig_d = glyph_to_svg_d(orig_font, og)
            ob = get_glyph_bounds(orig_font, og)
            mg = cmap_m.get(ord(ch), og)
            mod_d = glyph_to_svg_d(mod_font, mg)
            mb = get_glyph_bounds(mod_font, mg)
            source_tag = "horizontal"
        else:
            # 原字体竖排实际会渲染的字形（若原无 vert 则是横排原形）
            ovg = orig_vert.get(og, og)
            orig_d = glyph_to_svg_d(orig_font, ovg)
            ob = get_glyph_bounds(orig_font, ovg)
            mg = cmap_m.get(ord(ch), og)
            mvg = mod_vert.get(mg, mg)
            mod_d = glyph_to_svg_d(mod_font, mvg)
            mb = get_glyph_bounds(mod_font, mvg)
            if og in orig_vert:
                source_tag = "orig_vert"
            else:
                ex_g, ex_tag = _find_existing_vert_glyph(
                    orig_font, ch, og, meta, orig_vert, quotes_to_prime
                )
                if ex_g:
                    source_tag = ex_tag
                elif mvg != mg:
                    source_tag = "generated"
                else:
                    source_tag = "keep"

        # 计算原字形相对标尺的偏差（单位换算到 1000 UPEM）
        orig_dev = 0.0
        if ob and ruler_tgt:
            ocx = (ob[0] + ob[2]) / 2.0
            ocy = (ob[1] + ob[3]) / 2.0
            orig_dev = math.hypot(ocx - ruler_tgt[0] * upem, ocy - (em_bottom + ruler_tgt[1] * upem)) * (1000.0 / upem)

        mod_dev = 0.0
        active_slot = override
        if mb and tgt:
            mcx = (mb[0] + mb[2]) / 2.0
            mcy = (mb[1] + mb[3]) / 2.0
            mod_dev = math.hypot(mcx - tgt[0] * upem, mcy - (em_bottom + tgt[1] * upem)) * (1000.0 / upem)
        if active_slot == "ruler" and ruler_tgt:
            display_slot = nearest_grid_slot(ruler_tgt[0], ruler_tgt[1])
        elif active_slot == "orig" and ob:
            display_slot = nearest_grid_slot(
                ((ob[0] + ob[2]) / 2.0) / upem,
                (((ob[1] + ob[3]) / 2.0) - em_bottom) / upem,
            )
        else:
            display_slot = active_slot

        # 标黄条件：原位置超出容差，或竖排原无 vert 映射（需要旋转/接线）
        if mode == "v" and meta.get("v_action") != "keep" and og not in orig_vert:
            status = "warn" if source_tag in ("fe_form", "prime_quote", "named_vert") else "error"
        elif orig_dev > tol_1000 * 2.5 and orig_dev > 100:
            status = "error"
        elif orig_dev > tol_1000:
            status = "warn"
        else:
            status = "ok"

        size_hint = ""
        if profile == "standard" and mode == "h" and ob:
            rs = get_ruler_size(ruler, ch, "h")
            if rs and rs[0] > 0.08 and rs[1] > 0.08:
                ratio = max((ob[2] - ob[0]) / upem, (ob[3] - ob[1]) / upem) / max(rs[0], rs[1])
                if ratio > 1.38:
                    size_hint = f"偏大 {ratio:.2f}×"
                elif ratio < 0.65:
                    size_hint = f"偏小 {ratio:.2f}×"

        # 顺便计算修改前是否有实际位移
        changed = orig_d != mod_d
        # 对于原字体未接线但已有 U+FE41 等情况，提供原字形 bbox 供前端标记
        cards.append({
            "char": ch,
            "cp": meta.get("cp", f"U+{ord(ch):04X}"),
            "group": meta.get("group", "other"),
            "v_action": meta.get("v_action", "keep"),
            "present": True,
            "status": status,
            "source": source_tag,
            "changed": changed,
            "override": override,
            "rotation": int(rotations.get(ch, 0) or 0) % 360,
            "display_slot": display_slot,
            "orig_dev": round(orig_dev, 1),
            "mod_dev": round(mod_dev, 1),
            "size_hint": size_hint,
            "ruler_cx": round(ruler_tgt[0] * upem, 1) if ruler_tgt else upem / 2,
            "ruler_cy": round(em_bottom + ruler_tgt[1] * upem, 1) if ruler_tgt else em_bottom + upem / 2,
            "orig_d": orig_d,
            "mod_d": mod_d,
        })

    return {
        "mode": mode,
        "upem": upem,
        "em_top": round(vert_origin_y, 1),
        "em_bottom": round(em_bottom, 1),
        "tolerance": tol_1000,
        "cards": cards,
    }
