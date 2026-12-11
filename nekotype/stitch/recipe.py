"""
拼字记录数据结构（recipe）
仅保留拼字核心记录与导出选项，支持自动保存、导入导出、跨字体重放与冲突检测。
每条拼字记录仅保存规范指定的精简字段：
  目标字（key）、op（结构）、donor_a、donor_b、contours_a、contours_b、
  scale_a / offset_a / scale_b / offset_b（及可选 allow_replace）
"""

from __future__ import annotations

import copy
from typing import Any

from fontTools.ttLib import TTFont

from nekotype import APP_CREDIT, APP_EN_NAME, APP_VERSION

VALID_STITCH_FIELDS = (
    "op",
    "donor_a",
    "donor_b",
    "contours_a",
    "contours_b",
    "whole_a",
    "whole_b",
    "scale_a",
    "offset_a",
    "scale_b",
    "offset_b",
    "allow_replace",
)


def normalize_stitch_spec(raw_spec: dict[str, Any]) -> dict[str, Any]:
    """规整单条拼字记录为精简字段结构（向后兼容旧版配方输入）。"""
    op = "⿱" if raw_spec.get("op") == "⿱" else "⿰"
    scale_a = max(0.45, min(1.5, float(raw_spec.get("scale_a", 1.0))))
    offset_a = max(-500.0, min(500.0, float(raw_spec.get("offset_a", 0.0))))
    scale_b = max(0.45, min(1.5, float(raw_spec.get("scale_b", 1.0))))
    offset_b = max(-500.0, min(500.0, float(raw_spec.get("offset_b", 0.0))))

    out: dict[str, Any] = {
        "op": op,
        "donor_a": str(raw_spec.get("donor_a", "")),
        "donor_b": str(raw_spec.get("donor_b", "")),
        "contours_a": list(raw_spec["contours_a"]) if isinstance(raw_spec.get("contours_a"), list) else None,
        "contours_b": list(raw_spec["contours_b"]) if isinstance(raw_spec.get("contours_b"), list) else None,
        "scale_a": round(scale_a, 3),
        "offset_a": round(offset_a, 1),
        "scale_b": round(scale_b, 3),
        "offset_b": round(offset_b, 1),
    }
    if raw_spec.get("whole_a"):
        out["whole_a"] = True
    if raw_spec.get("whole_b"):
        out["whole_b"] = True
    if raw_spec.get("allow_replace"):
        out["allow_replace"] = True
    return out


def make_default_recipe(font_name: str = "", font_hash: str = "") -> dict[str, Any]:
    """生成一套干净的拼字记录对象。"""
    return {
        "schema": "nekotype.stitch.v2",
        "app": f"{APP_EN_NAME} {APP_VERSION}",
        "credit": APP_CREDIT,
        "source_font_name": font_name,
        "source_font_hash": font_hash,
        "stitches": {},
        "export": {
            "rename_enabled": False,
            "bump_mode": "minor",  # minor (+0.001) | major (+0.1)
            "custom_family_name": "",
            "include_credit": False,
            "include_recipe_file": True,
        },
    }


def normalize_recipe(raw: dict[str, Any], font_name: str = "", font_hash: str = "") -> dict[str, Any]:
    """规范化导入的拼字记录（兼容 v1 配方与 v2 拼字记录）。"""
    base = make_default_recipe(
        font_name=font_name or str(raw.get("source_font_name") or raw.get("source_font_hint") or ""),
        font_hash=font_hash or str(raw.get("source_font_hash") or ""),
    )

    raw_stitches = raw.get("stitches", {})
    if isinstance(raw_stitches, dict):
        for ch, spec in raw_stitches.items():
            if isinstance(ch, str) and len(ch) == 1 and isinstance(spec, dict):
                base["stitches"][ch] = normalize_stitch_spec(spec)

    raw_exp = raw.get("export", {})
    if isinstance(raw_exp, dict):
        exp = base["export"]
        if "rename_enabled" in raw_exp:
            exp["rename_enabled"] = bool(raw_exp["rename_enabled"])
        if raw_exp.get("bump_mode") in ("minor", "major"):
            exp["bump_mode"] = raw_exp["bump_mode"]
        if isinstance(raw_exp.get("custom_family_name"), str):
            exp["custom_family_name"] = raw_exp["custom_family_name"].strip()
        if "include_credit" in raw_exp:
            exp["include_credit"] = bool(raw_exp["include_credit"])
        if "include_recipe_file" in raw_exp:
            exp["include_recipe_file"] = bool(raw_exp["include_recipe_file"])

    return base


def detect_replay_conflicts(font: TTFont, recipe: dict[str, Any]) -> list[dict[str, Any]]:
    """
    将拼字记录导入到当前字体时检测冲突项：
    - 目标字在当前字体已存在（默认禁止覆盖，需用户明确删除或允许替换）
    - 来源字 donor_a / donor_b 在当前字体缺失
    - 手动轮廓索引越界
    """
    from nekotype.shared.glyph_ops import glyph_to_contours

    cmap = font.getBestCmap() or {}
    conflicts: list[dict[str, Any]] = []

    for target_ch, spec in recipe.get("stitches", {}).items():
        if len(target_ch) == 1 and ord(target_ch) in cmap and not spec.get("allow_replace"):
            conflicts.append({
                "target": target_ch,
                "severity": "warn",
                "reason": f"当前字体已包含「{target_ch}」，默认不会覆盖原字形（导出时将跳过，除非删除或开启替换）。",
            })
        da = spec.get("donor_a", "")
        db = spec.get("donor_b", "")
        missing = [c for c in (da, db) if len(c) == 1 and ord(c) not in cmap]
        if missing:
            conflicts.append({
                "target": target_ch,
                "severity": "error",
                "reason": f"拼字「{target_ch}」的来源字 {'、'.join(missing)} 在当前字体中缺失，需要重新挑选候选。",
            })
            continue
        for dch, key in ((da, "contours_a"), (db, "contours_b")):
            idxs = spec.get(key)
            if isinstance(idxs, list) and len(dch) == 1 and ord(dch) in cmap:
                cnt = len(glyph_to_contours(font, cmap[ord(dch)]))
                if any(i < 0 or i >= cnt for i in idxs):
                    conflicts.append({
                        "target": target_ch,
                        "severity": "warn",
                        "reason": f"拼字「{target_ch}」来源字「{dch}」轮廓数量已变（当前 {cnt} 条），请重新确认轮廓分组。",
                    })

    return conflicts
