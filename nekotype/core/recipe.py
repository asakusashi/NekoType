"""
配方数据结构与两套规则预设（standard / handwriting）
支持 JSON 保存、载入重放、同类字体复用与冲突检测。
"""

from __future__ import annotations

import copy
from typing import Any

from fontTools.ttLib import TTFont

from nekotype import APP_CREDIT, APP_EN_NAME, APP_VERSION

# 所有支持的感叹号/问号连字组合（核心 11 个 + 扩展 4 个）
DEFAULT_EXCLAIM_COMBOS: list[str] = [
    "！！！！！",
    "！！！！",
    "！！！？",
    "？！！！",
    "！！！",
    "！！？",
    "？！！",
    "！！",
    "！？",
    "？！",
    "？？",
]

EXTRA_EXCLAIM_COMBOS: list[str] = [
    "！？！",
    "？？！",
    "！？？",
    "？？？",
]

ALL_EXCLAIM_COMBOS: list[str] = DEFAULT_EXCLAIM_COMBOS + EXTRA_EXCLAIM_COMBOS


def make_default_recipe(profile: str = "standard", font_name: str = "") -> dict[str, Any]:
    """生成一套干净的默认配方（standard 标准字体 / handwriting 手写字体）。"""
    is_hw = profile == "handwriting"
    return {
        "schema": "nekotype.recipe.v1",
        "app": f"{APP_EN_NAME} {APP_VERSION}",
        "credit": APP_CREDIT,
        "source_font_hint": font_name,
        "profile": "handwriting" if is_hw else "standard",
        # 偏差容差（以 1000 UPEM 为基准；实际处理时会按字体 UPEM 等比缩放）
        "tolerance": 80 if is_hw else 20,
        "vmetrics": {
            "enabled": True,
            "fix_tsb": True,
            "baseline_mode": "mean_ink" if is_hw else "standard_em",
            "fix_vhea_sign": True,
            "fix_blank_advance": True,
            "fix_h_linegap": False,
            "target_h_linegap": 0,
            # vpal 竖排松紧（0.0 ~ 1.0；手写默认微紧 0.25，标准默认 0.0 关闭）
            "vpal_enabled": is_hw,
            "vpal_strength": 0.25 if is_hw else 0.0,
            # 连续标点收紧（vhal + vkrn，0.0 ~ 1.0）
            "punct_squeeze_enabled": True,
            "punct_squeeze_strength": 0.7 if not is_hw else 0.55,
        },
        "punctuation": {
            "enabled": True,
            "fix_horizontal": True,
            "fix_vertical": True,
            "wire_existing_vert": True,
            "generate_missing_vert": True,
            "quotes_to_double_prime": True,  # “ ” ‘ ’ -> 〝 〟
            "small_kana_vert": True,         # ぁぃっゃ... 往右上微偏
            "rotate_colon_vert": False,      # 日式规范默认 ：； 不旋转居中
            "h_overrides": {},               # {char: 'ruler'|'orig'|'tl'..'br'}
            "v_overrides": {},               # {char: 'ruler'|'orig'|'tl'..'br'}
            "h_rotations": {},               # {char: 90|180|270} 顺时针旋转角度
            "v_rotations": {},               # {char: 90|180|270} 顺时针旋转角度
        },
        "ligatures": {
            "enabled": True,
            "exclaim_enabled": True,
            "combos": list(DEFAULT_EXCLAIM_COMBOS),
            "compensate_stroke": not is_hw,   # 标准字体补偿笔画粗细，手写不补偿
            "stroke_comp_factor": 0.35 if not is_hw else 0.0,
            "handwriting_jitter": 0.18 if is_hw else 0.0,  # 0.0 ~ 1.0 轻微随机倾斜/高低
            "jitter_seed": 2026,
            "ss01_slanted_exclaim": False,    # 可选斜感叹号替代集（ss01）
            "ss01_slant_deg": 11.0,
            "long_wave": True,                # 〜〜 / ～～ -> 长波浪（两套规则均默认开）
            "long_dash": not is_hw,           # —— -> 不断开长破折号（标准默认开，手写默认关）
            "six_dot_ellipsis": not is_hw,    # …… -> 均匀 6 点省略号（标准默认开，手写默认关）
        },
        # 拼字补字记录：{char: {ids, op, donor_a, donor_b, split_a, split_b,
        #               contours_a, contours_b, scale_b, offset_b, union}}
        "stitches": {},
        "export": {
            "name_suffix": "整修",
            "version_num": 1,
            "include_recipe_file": True,
            "custom_family_name": "",
        },
    }


def apply_profile_defaults(recipe: dict[str, Any], profile: str, keep_user_work: bool = True) -> dict[str, Any]:
    """切换规则预设（标准 / 手写），默认保留已确认的拼字与手动标点九宫格覆盖。"""
    fresh = make_default_recipe(profile, recipe.get("source_font_hint", ""))
    if keep_user_work:
        fresh["stitches"] = copy.deepcopy(recipe.get("stitches", {}))
        fresh["punctuation"]["h_overrides"] = copy.deepcopy(
            recipe.get("punctuation", {}).get("h_overrides", {})
        )
        fresh["punctuation"]["v_overrides"] = copy.deepcopy(
            recipe.get("punctuation", {}).get("v_overrides", {})
        )
        fresh["punctuation"]["h_rotations"] = copy.deepcopy(
            recipe.get("punctuation", {}).get("h_rotations", {})
        )
        fresh["punctuation"]["v_rotations"] = copy.deepcopy(
            recipe.get("punctuation", {}).get("v_rotations", {})
        )
        fresh["export"] = copy.deepcopy(recipe.get("export", fresh["export"]))
    return fresh


def normalize_recipe(raw: dict[str, Any]) -> dict[str, Any]:
    """补全缺失字段，保证旧版配方或部分更新 JSON 也能安全合并。"""
    profile = raw.get("profile", "standard")
    if profile not in ("standard", "handwriting"):
        profile = "standard"
    base = make_default_recipe(profile, raw.get("source_font_hint", ""))

    def deep_merge(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
        for k, v in src.items():
            if k in ("h_overrides", "v_overrides", "h_rotations", "v_rotations", "stitches") and isinstance(v, dict):
                dst[k] = copy.deepcopy(v)
            elif k in dst and isinstance(dst[k], dict) and isinstance(v, dict):
                deep_merge(dst[k], v)
            else:
                dst[k] = copy.deepcopy(v)
        return dst

    merged = deep_merge(base, raw)
    # 数值边界约束
    merged["tolerance"] = max(0, min(250, int(round(float(merged.get("tolerance", 20))))))
    vm = merged["vmetrics"]
    vm["vpal_strength"] = max(0.0, min(1.0, float(vm.get("vpal_strength", 0.0))))
    vm["punct_squeeze_strength"] = max(0.0, min(1.0, float(vm.get("punct_squeeze_strength", 0.6))))
    lig = merged["ligatures"]
    lig["handwriting_jitter"] = max(0.0, min(1.0, float(lig.get("handwriting_jitter", 0.0))))
    lig["stroke_comp_factor"] = max(0.0, min(1.0, float(lig.get("stroke_comp_factor", 0.0))))
    lig["ss01_slant_deg"] = max(-25.0, min(25.0, float(lig.get("ss01_slant_deg", 11.0))))
    valid_combos = [c for c in lig.get("combos", []) if c in ALL_EXCLAIM_COMBOS]
    # 严格按长度降序排列，防止短连字抢先匹配
    valid_combos.sort(key=lambda s: (-len(s), ALL_EXCLAIM_COMBOS.index(s)))
    lig["combos"] = valid_combos
    exp = merged["export"]
    exp["version_num"] = max(1, int(exp.get("version_num", 1)))
    return merged


def detect_replay_conflicts(font: TTFont, recipe: dict[str, Any]) -> list[dict[str, Any]]:
    """
    将配方重放到当前字体时，检测所有冲突项（需用户确认的项目）：
    - 拼字目标字在新字体里已存在
    - 拼字来源字 donor_a / donor_b 在新字体里缺失
    - 拼字保存的手动轮廓索引超出新字体来源字的轮廓数
    - 手动标点覆盖对应的标点在新字体里缺失
    - 感叹号连字缺少 ！ 或 ？
    """
    from nekotype.core.glyph_ops import glyph_to_contours

    cmap = font.getBestCmap() or {}
    conflicts: list[dict[str, Any]] = []

    lig = recipe.get("ligatures", {})
    if lig.get("enabled") and lig.get("exclaim_enabled") and lig.get("combos"):
        if ord("！") not in cmap:
            conflicts.append({
                "module": "ligatures",
                "target": "！",
                "severity": "error",
                "reason": "新字体缺少全角感叹号「！」，含 ！ 的连字无法生成。",
            })
        if ord("？") not in cmap:
            conflicts.append({
                "module": "ligatures",
                "target": "？",
                "severity": "warn",
                "reason": "新字体缺少全角问号「？」，含 ？ 的连字将被跳过。",
            })

    punct = recipe.get("punctuation", {})
    for mode_key, mode_label in (("h_overrides", "横排标点"), ("v_overrides", "竖排标点")):
        for ch in punct.get(mode_key, {}):
            if len(ch) == 1 and ord(ch) not in cmap:
                conflicts.append({
                    "module": "punctuation",
                    "target": ch,
                    "severity": "warn",
                    "reason": f"{mode_label}手动位置「{ch}」在新字体中不存在，已忽略。",
                })

    for target_ch, spec in recipe.get("stitches", {}).items():
        if len(target_ch) == 1 and ord(target_ch) in cmap:
            conflicts.append({
                "module": "stitcher",
                "target": target_ch,
                "severity": "info",
                "reason": f"新字体已自带「{target_ch}」，重放将覆盖该字形（可删除此拼字以保留原字）。",
            })
        da = spec.get("donor_a", "")
        db = spec.get("donor_b", "")
        missing = [c for c in (da, db) if len(c) == 1 and ord(c) not in cmap]
        if missing:
            conflicts.append({
                "module": "stitcher",
                "target": target_ch,
                "severity": "error",
                "reason": f"拼字「{target_ch}」的来源字 {'、'.join(missing)} 在新字体中缺失，需重新选候选。",
            })
            continue
        # 检查手动轮廓分组索引是否越界
        for side, dch, key in (("A", da, "contours_a"), ("B", db, "contours_b")):
            idxs = spec.get(key)
            if isinstance(idxs, list) and len(dch) == 1 and ord(dch) in cmap:
                cnt = len(glyph_to_contours(font, cmap[ord(dch)]))
                if any(i < 0 or i >= cnt for i in idxs):
                    conflicts.append({
                        "module": "stitcher",
                        "target": target_ch,
                        "severity": "warn",
                        "reason": f"拼字「{target_ch}」来源字「{dch}」的轮廓数量已变化（当前 {cnt} 条），请重新确认手动分组。",
                    })

    return conflicts
