"""
模块 0：体检报告与自动风格识别（audit）
- 自动判断字体风格（标准 vs 手写）并给出推荐理由
- 检查 GSUB/GPOS 特性、竖排标点覆盖与未接线字形、vmtx/vhea/lineGap 竖排度量、
  标点位置与神龙标尺偏差、简/繁/日常用字缺字清单
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from fontTools.ttLib import TTFont

from nekotype.core.glyph_ops import estimate_stroke_thickness, get_glyph_bounds
from nekotype.core.ot_builder import get_feature_tags, read_ligature_map, read_single_subst_map
from nekotype.core.ruler import get_ruler_size, get_target_center, load_common_chars


def detect_font_style(font: TTFont) -> dict[str, Any]:
    """
    统计代表汉字的墨迹中心离散程度与笔画粗细波动，自动推荐「标准」或「手写」规则。
    """
    upem = float(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    common = load_common_chars()
    probes = common.get("probe_chars", "")

    cx_vals: list[float] = []
    cy_vals: list[float] = []
    w_vals: list[float] = []
    h_vals: list[float] = []
    glyph_names: list[str] = []

    for ch in probes:
        g = cmap.get(ord(ch))
        if not g:
            continue
        b = get_glyph_bounds(font, g)
        if not b:
            continue
        x0, y0, x1, y1 = b
        w = (x1 - x0) / upem
        h = (y1 - y0) / upem
        # 排除「一」「二」「人」等极端矮窄字对中心波动的干扰
        if w < 0.35 or h < 0.35:
            continue
        cx_vals.append(((x0 + x1) / 2.0) / upem)
        cy_vals.append(((y0 + y1) / 2.0) / upem)
        w_vals.append(w)
        h_vals.append(h)
        glyph_names.append(g)

    if len(cx_vals) < 12:
        return {
            "recommended": "standard",
            "confidence": "low",
            "sample_count": len(cx_vals),
            "center_std_units": 0.0,
            "size_std_units": 0.0,
            "stroke_cv": 0.0,
            "mean_ink_cy": round(0.38 * upem, 1),
            "reason": "样本汉字较少，默认推荐「标准字体」规则。",
        }

    cx_std = statistics.pstdev(cx_vals) * 1000.0
    cy_std = statistics.pstdev(cy_vals) * 1000.0
    center_std = math.hypot(cx_std, cy_std)
    size_std = math.hypot(statistics.pstdev(w_vals), statistics.pstdev(h_vals)) * 1000.0
    mean_cy = statistics.mean(cy_vals) * upem

    thicknesses = estimate_stroke_thickness(font, glyph_names[:45])
    stroke_cv = 0.0
    if len(thicknesses) >= 10:
        m_th = statistics.mean(thicknesses)
        if m_th > 1.0:
            stroke_cv = statistics.pstdev(thicknesses) / m_th

    # 综合评分：手写体通常墨迹中心波动 > 32u、字形大小波动 > 88u 或笔画粗细 CV > 0.22
    score = 0
    reasons: list[str] = []
    if center_std >= 32.0:
        score += 2
        reasons.append(f"墨迹中心离散度较大（{center_std:.1f}u）")
    elif center_std >= 23.0:
        score += 1
        reasons.append(f"墨迹中心略松散（{center_std:.1f}u）")
    else:
        reasons.append(f"墨迹中心规整（{center_std:.1f}u）")

    if size_std >= 88.0:
        score += 1
        reasons.append(f"字身宽高起伏明显（{size_std:.1f}u）")

    if stroke_cv >= 0.22:
        score += 1
        reasons.append(f"笔画粗细波动明显（CV {stroke_cv:.2f}）")

    recommended = "handwriting" if score >= 2 else "standard"
    confidence = "high" if (score >= 3 or score == 0) else "medium"
    label = "手写字体（宽松）" if recommended == "handwriting" else "标准字体"
    return {
        "recommended": recommended,
        "confidence": confidence,
        "sample_count": len(cx_vals),
        "center_std_units": round(center_std, 1),
        "size_std_units": round(size_std, 1),
        "stroke_cv": round(stroke_cv, 3),
        "mean_ink_cy": round(mean_cy, 1),
        "reason": f"推荐「{label}」：{'，'.join(reasons)}。",
    }


def get_font_basic_info(font: TTFont, file_name: str = "") -> dict[str, Any]:
    upem = int(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    cjk_count = sum(1 for cp in cmap if 0x4E00 <= cp <= 0x9FFF)
    name_tbl = font["name"]

    def best_name(nid: int) -> str:
        # 优先简体中文 (0x0804) / 日文 (0x0411) / 英文 (0x0409)
        for lang in (0x0804, 0x0404, 0x0411, 0x0409):
            rec = name_tbl.getName(nid, 3, 1, lang)
            if rec:
                return rec.toUnicode().strip()
        rec = name_tbl.getFirstDebugName((nid,)) if hasattr(name_tbl, "getFirstDebugName") else None
        if rec:
            return str(rec).strip()
        for r in name_tbl.names:
            if r.nameID == nid:
                try:
                    return r.toUnicode().strip()
                except Exception:
                    pass
        return ""

    family = best_name(16) or best_name(1) or file_name.rsplit(".", 1)[0]
    subfamily = best_name(17) or best_name(2) or "Regular"
    version_str = best_name(5) or f"Version {font['head'].fontRevision:.3f}"

    return {
        "file_name": file_name,
        "family": family,
        "subfamily": subfamily,
        "version": version_str,
        "upem": upem,
        "num_glyphs": len(font.getGlyphOrder()),
        "cmap_count": len(cmap),
        "cjk_basic_count": cjk_count,
        "is_ttf": "glyf" in font,
        "tables": sorted(font.keys()),
    }


def run_audit(
    font: TTFont,
    ruler: dict[str, Any],
    tolerance_1000: int = 20,
    profile: str = "standard",
    file_name: str = "",
) -> dict[str, Any]:
    """生成完整体检报告（红/黄/绿条目 + 一键修复 action key + 缺字清单）。"""
    upem = float(font["head"].unitsPerEm)
    tol = tolerance_1000 * (upem / 1000.0)
    cmap = font.getBestCmap() or {}
    em_top = 0.88 * upem
    em_bottom = em_top - upem

    style_info = detect_font_style(font)
    basic = get_font_basic_info(font, file_name=file_name)

    gsub_feats = get_feature_tags(font, "GSUB")
    gpos_feats = get_feature_tags(font, "GPOS")
    vert_map = read_single_subst_map(font, "vert")
    dlig_map = read_ligature_map(font, "dlig")

    items: list[dict[str, Any]] = []

    # 1. OpenType 特性检查
    has_vert = "vert" in gsub_feats
    has_vrt2 = "vrt2" in gsub_feats
    has_dlig = "dlig" in gsub_feats
    has_vpal = "vpal" in gpos_feats
    has_vkrn = "vkrn" in gpos_feats or "vhal" in gpos_feats

    if has_vert:
        items.append({
            "id": "ot_vert",
            "category": "OpenType 特性",
            "title": "竖排替换表 vert",
            "status": "ok",
            "summary": f"已存在 vert（{len(vert_map)} 条映射）" + ("，同时含 vrt2" if has_vrt2 else ""),
            "fix_action": None,
            "tab": "punctuation",
        })
    else:
        items.append({
            "id": "ot_vert",
            "category": "OpenType 特性",
            "title": "竖排替换表 vert",
            "status": "error",
            "summary": "缺少 GSUB vert 特性，PS 竖排时标点与括号无法自动切换竖排形。",
            "fix_action": "fix_punctuation",
            "tab": "punctuation",
        })

    if has_dlig and len(dlig_map) >= 4:
        items.append({
            "id": "ot_dlig",
            "category": "OpenType 特性",
            "title": "自由连字 dlig",
            "status": "ok",
            "summary": f"已存在 dlig（{len(dlig_map)} 条连字）。",
            "fix_action": "fix_ligatures",
            "tab": "ligatures",
        })
    else:
        items.append({
            "id": "ot_dlig",
            "category": "OpenType 特性",
            "title": "自由连字 dlig",
            "status": "warn",
            "summary": "缺少 ！？ 并排连字或长波浪连字（可在「连字」中一键生成）。",
            "fix_action": "fix_ligatures",
            "tab": "ligatures",
        })

    # 2. 竖排标点覆盖与未接线检查
    core_vert_chars = "、。，．「」『』（）《》〈〉【】〔〕…—～ー"
    present_core = [ch for ch in core_vert_chars if ord(ch) in cmap]
    wired = 0
    unwired_fe: list[str] = []
    missing_vert: list[str] = []
    punct_meta = ruler.get("punctuation", {})

    for ch in present_core:
        g = cmap[ord(ch)]
        if g in vert_map:
            wired += 1
            continue
        meta = punct_meta.get(ch, {})
        found_fe = False
        for cp in meta.get("fe_cps", []):
            fg = cmap.get(cp)
            if fg and get_glyph_bounds(font, fg):
                found_fe = True
                break
        if found_fe:
            unwired_fe.append(ch)
        else:
            missing_vert.append(ch)

    if not present_core:
        vp_status = "warn"
        vp_msg = "未检测到常用全角中文标点。"
    elif len(unwired_fe) == 0 and len(missing_vert) == 0:
        vp_status = "ok"
        vp_msg = f"核心竖排标点 {wired}/{len(present_core)} 已全部接进 vert。"
    elif len(unwired_fe) > 0:
        vp_status = "error" if wired == 0 else "warn"
        vp_msg = f"已接 {wired}/{len(present_core)}；有 {len(unwired_fe)} 个已有竖排形但未接进 vert（{''.join(unwired_fe[:10])}），另有 {len(missing_vert)} 个需旋转/平移生成。"
    else:
        vp_status = "error" if wired < len(present_core) // 2 else "warn"
        vp_msg = f"已接 {wired}/{len(present_core)}；缺 {len(missing_vert)} 个竖排形（{''.join(missing_vert[:10])}），可自动生成。"

    items.append({
        "id": "vert_punct_cov",
        "category": "竖排标点",
        "title": "竖排标点覆盖",
        "status": vp_status,
        "summary": vp_msg,
        "detail": {"wired": wired, "total": len(present_core), "unwired": unwired_fe, "missing": missing_vert},
        "fix_action": "fix_punctuation" if vp_status != "ok" else None,
        "tab": "punctuation",
    })

    # 3. 竖排度量检查（vhea / vmtx / tsb / 空白字）
    has_vhea = "vhea" in font
    has_vmtx = "vmtx" in font
    vhea_bad_sign = False
    vhea_desc = None
    vhea_num = 0
    if has_vhea:
        vh = font["vhea"]
        vhea_desc = int(vh.descent)
        vhea_num = int(getattr(vh, "numberOfVMetrics", 0))
        if vh.descent > 0 or vh.ascent <= 0:
            vhea_bad_sign = True

    nonzero_tsb = 0
    zero_vadv_count = 0
    total_vmtx = 0
    blank_zero_vadv: list[str] = []
    if has_vmtx:
        vm = font["vmtx"].metrics
        total_vmtx = len(vm)
        nonzero_tsb = sum(1 for _, tsb in vm.values() if tsb != 0)
        zero_vadv_count = sum(1 for adv, _ in vm.values() if adv == 0)
        for bg in (".notdef", cmap.get(0x3000), cmap.get(0x0020)):
            if bg and bg in vm and vm[bg][0] == 0:
                blank_zero_vadv.append(bg)

    if not has_vhea or not has_vmtx:
        items.append({
            "id": "vmtx_tsb",
            "category": "竖排度量",
            "title": "vhea / vmtx 竖排度量表",
            "status": "error",
            "summary": "缺少 vhea 或 vmtx 表，PS 竖排高度与基线将依赖猜测。",
            "fix_action": "fix_vmetrics",
            "tab": "vmetrics",
        })
    elif zero_vadv_count > max(10, int(total_vmtx * 0.05)):
        items.append({
            "id": "vmtx_tsb",
            "category": "竖排度量",
            "title": "vmtx 竖排步进与顶部边距",
            "status": "error",
            "summary": f"有 {zero_vadv_count}/{total_vmtx} 个字形的竖排高度 advanceHeight 为 0（且 {nonzero_tsb} 条 tsb 非 0），在 PS 竖排中会导致字间距塌缩/重叠。",
            "fix_action": "fix_vmetrics",
            "tab": "vmetrics",
        })
    elif nonzero_tsb < max(10, int(total_vmtx * 0.05)):
        items.append({
            "id": "vmtx_tsb",
            "category": "竖排度量",
            "title": "vmtx 顶部边距（tsb）",
            "status": "error",
            "summary": f"vmtx 共 {total_vmtx} 条（numberOfVMetrics={vhea_num}），仅 {nonzero_tsb} 条 tsb 非 0；矮字（一、ー、…）会顶着格子上沿排。",
            "fix_action": "fix_vmetrics",
            "tab": "vmetrics",
        })
    else:
        items.append({
            "id": "vmtx_tsb",
            "category": "竖排度量",
            "title": "vmtx 顶部边距（tsb）",
            "status": "ok",
            "summary": f"vmtx 正常（{nonzero_tsb}/{total_vmtx} 条 tsb 非 0）。",
            "fix_action": None,
            "tab": "vmetrics",
        })

    if has_vhea and vhea_bad_sign:
        items.append({
            "id": "vhea_sign",
            "category": "竖排度量",
            "title": "vhea 正负号",
            "status": "error",
            "summary": f"vhea.descent = {vhea_desc:+}（应为负值，如 -{int(upem // 2)}），可能导致竖排行位置异常。",
            "fix_action": "fix_vmetrics",
            "tab": "vmetrics",
        })
    elif has_vhea:
        items.append({
            "id": "vhea_sign",
            "category": "竖排度量",
            "title": "vhea 正负号",
            "status": "ok",
            "summary": f"ascent={font['vhea'].ascent}, descent={font['vhea'].descent}，符号正确。",
            "fix_action": None,
            "tab": "vmetrics",
        })

    if blank_zero_vadv:
        items.append({
            "id": "blank_vadv",
            "category": "竖排度量",
            "title": "空白字竖排宽度",
            "status": "warn",
            "summary": f"{', '.join(blank_zero_vadv)} 的竖排 advanceHeight 为 0，可能导致全角空格塌缩。",
            "fix_action": "fix_vmetrics",
            "tab": "vmetrics",
        })

    h_linegap = int(font["hhea"].lineGap)
    if h_linegap > upem * 0.45:
        items.append({
            "id": "h_linegap",
            "category": "全局度量",
            "title": "横排行距 lineGap",
            "status": "warn",
            "summary": f"hhea.lineGap = {h_linegap}（相对 UPEM={int(upem)} 偏大，可在「竖排」中勾选压缩）。",
            "fix_action": "fix_h_linegap",
            "tab": "vmetrics",
        })
    else:
        items.append({
            "id": "h_linegap",
            "category": "全局度量",
            "title": "横排行距 lineGap",
            "status": "ok",
            "summary": f"hhea.lineGap = {h_linegap}，处于正常范围。",
            "fix_action": None,
            "tab": "vmetrics",
        })

    if not has_vpal and not has_vkrn:
        items.append({
            "id": "gpos_vert",
            "category": "竖排间距",
            "title": "比例间距 vpal / 标点紧排 vkrn",
            "status": "warn",
            "summary": "尚未配置 GPOS vpal / vhal / vkrn，连续标点（」。、！」）会空出半格。",
            "fix_action": "fix_vmetrics",
            "tab": "vmetrics",
        })
    else:
        items.append({
            "id": "gpos_vert",
            "category": "竖排间距",
            "title": "比例间距 vpal / 标点紧排 vkrn",
            "status": "ok",
            "summary": f"已含 GPOS 特性：{', '.join(t for t in ('vpal', 'vhal', 'vkrn') if t in gpos_feats)}。",
            "fix_action": None,
            "tab": "vmetrics",
        })

    # 4. 标点位置与神龙标尺对比
    off_h: list[str] = []
    bad_h: list[str] = []
    size_hints: list[str] = []
    for ch, meta in punct_meta.items():
        if meta.get("group") in ("quote_open", "quote_close"):
            continue
        g = cmap.get(ord(ch))
        if not g:
            continue
        aw = font["hmtx"].metrics[g][0]
        if aw < 0.78 * upem:
            continue
        b = get_glyph_bounds(font, g)
        if not b:
            continue
        cx = ((b[0] + b[2]) / 2.0) / upem
        cy = (((b[1] + b[3]) / 2.0) - em_bottom) / upem
        tgt = get_target_center(ruler, ch, "h")
        if tgt:
            dist = math.hypot((cx - tgt[0]) * upem, (cy - tgt[1]) * upem)
            if dist > tol * 2.5 and dist > 100 * (upem / 1000.0):
                bad_h.append(ch)
            elif dist > tol:
                off_h.append(ch)
        if profile == "standard":
            rs = get_ruler_size(ruler, ch, "h")
            if rs and rs[0] > 0.08 and rs[1] > 0.08:
                gw = (b[2] - b[0]) / upem
                gh = (b[3] - b[1]) / upem
                ratio = max(gw, gh) / max(rs[0], rs[1])
                if ratio > 1.38 or ratio < 0.65:
                    size_hints.append(f"{ch}({ratio:.2f}×)")

    if bad_h:
        items.append({
            "id": "punct_pos",
            "category": "标点位置",
            "title": f"横排标点 vs 标尺（容差 {tolerance_1000}u）",
            "status": "error",
            "summary": f"{len(bad_h)} 个明显偏离（{''.join(bad_h[:10])}），{len(off_h)} 个轻微偏离（{''.join(off_h[:10])}）。",
            "fix_action": "fix_punctuation",
            "tab": "punctuation",
        })
    elif off_h:
        items.append({
            "id": "punct_pos",
            "category": "标点位置",
            "title": f"横排标点 vs 标尺（容差 {tolerance_1000}u）",
            "status": "warn",
            "summary": f"{len(off_h)} 个超出当前容差（{''.join(off_h[:12])}）。",
            "fix_action": "fix_punctuation",
            "tab": "punctuation",
        })
    else:
        items.append({
            "id": "punct_pos",
            "category": "标点位置",
            "title": f"横排标点 vs 标尺（容差 {tolerance_1000}u）",
            "status": "ok",
            "summary": "所有全角横排标点均在标尺容差范围内。",
            "fix_action": None,
            "tab": "punctuation",
        })

    if profile == "standard" and size_hints:
        items.append({
            "id": "punct_size",
            "category": "标点大小",
            "title": "标点尺寸提示（仅标准模式）",
            "status": "warn",
            "summary": f"与神龙标尺差异较大：{'、'.join(size_hints[:8])}（工具默认不自动缩放形状）。",
            "fix_action": None,
            "tab": "punctuation",
        })

    # 5. 常用字缺字检查
    common = load_common_chars()
    missing_sets: dict[str, Any] = {}
    for key, sinfo in common["sets"].items():
        chars = sinfo["chars"]
        miss = [ch for ch in chars if ord(ch) not in cmap]
        missing_sets[key] = {
            "label": sinfo["label"],
            "total": len(chars),
            "missing_count": len(miss),
            "missing_preview": "".join(miss[:200]),
            "missing_chars": "".join(miss),
        }

    sc_miss = missing_sets["sc_l1"]["missing_count"]
    tc_miss = missing_sets["tc_common"]["missing_count"]
    jp_miss = missing_sets["jp_l1"]["missing_count"]
    if sc_miss == 0 and tc_miss < 50:
        m_status = "ok"
    elif sc_miss <= 20:
        m_status = "warn"
    else:
        m_status = "error"
    items.append({
        "id": "missing_chars",
        "category": "缺字检查",
        "title": "汉化常用字覆盖",
        "status": m_status,
        "summary": f"简体常用缺 {sc_miss} 字 · 繁体差异缺 {tc_miss} 字 · 日文汉字缺 {jp_miss} 字（可直接送入「拼字」补齐）。",
        "fix_action": "open_stitcher",
        "tab": "stitcher",
    })

    counts = {
        "ok": sum(1 for it in items if it["status"] == "ok"),
        "warn": sum(1 for it in items if it["status"] == "warn"),
        "error": sum(1 for it in items if it["status"] == "error"),
    }

    return {
        "basic": basic,
        "style": style_info,
        "gsub_features": gsub_feats,
        "gpos_features": gpos_feats,
        "counts": counts,
        "items": items,
        "missing_sets": missing_sets,
    }
