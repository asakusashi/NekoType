"""
OpenType 增量合并写入引擎（ot_merge）
严格遵循《修字台设计意见稿》第六节与《字体修改与跨平台发布规范》：
1. 只追加、不删除：原字体中所有既有 Lookup 与按语言区分的规则原封不动
2. GSUB Lookup 严格按索引递增顺序编排：
   ① vert / vrt2 基础竖排替换
   ② 波浪连字（同时挂入 liga 与 dlig）
   ③ 兜底竖排替换（如 uni3030 -> uni3030.vert）
   ④ salt + ss01 斜感叹号替代
   ⑤ ！？ 与斜叹号连字（挂入 dlig，索引必须 > ④，首字形下按长度 5->4->3->2 降序）
   ⑥ aalt 追加候选
3. FeatureList 按标签字母升序排列，重映射 DFLT / cyrl / grek / hani / kana / latn 全部 6 个脚本的 FeatureIndex 并去重
4. GPOS 增量追加 vpal / vhal / vkrn，不动原字体已有 GPOS Lookup
"""

from __future__ import annotations

from typing import Any

from fontTools.otlLib.builder import (
    AlternateSubstBuilder,
    LigatureSubstBuilder,
    PairPosBuilder,
    SinglePosBuilder,
    SingleSubstBuilder,
    buildValue,
)
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables

ALL_TARGET_SCRIPTS = ("DFLT", "cyrl", "grek", "hani", "kana", "latn")


def _ensure_ot_table(font: TTFont, tag: str) -> Any:
    """若字体缺少 GSUB/GPOS 表，创建一个干净的 1.0 骨架表。"""
    if tag in font:
        tbl = font[tag].table
        if tbl.ScriptList is None:
            tbl.ScriptList = otTables.ScriptList()
            tbl.ScriptList.ScriptRecord = []
        if tbl.FeatureList is None:
            tbl.FeatureList = otTables.FeatureList()
            tbl.FeatureList.FeatureRecord = []
        if tbl.LookupList is None:
            tbl.LookupList = otTables.LookupList()
            tbl.LookupList.Lookup = []
        return tbl

    table_wrap = newTable(tag)
    tbl = otTables.GSUB() if tag == "GSUB" else otTables.GPOS()
    tbl.Version = 0x00010000
    tbl.ScriptList = otTables.ScriptList()
    tbl.ScriptList.ScriptRecord = []
    tbl.FeatureList = otTables.FeatureList()
    tbl.FeatureList.FeatureRecord = []
    tbl.LookupList = otTables.LookupList()
    tbl.LookupList.Lookup = []
    table_wrap.table = tbl
    font[tag] = table_wrap
    return tbl


def get_feature_tags(font: TTFont, table_tag: str) -> set[str]:
    if table_tag not in font:
        return set()
    tbl = font[table_tag].table
    if not tbl.FeatureList:
        return set()
    return {fr.FeatureTag for fr in tbl.FeatureList.FeatureRecord}


def read_single_subst_map(font: TTFont, feature_tag: str = "vert") -> dict[str, str]:
    mapping: dict[str, str] = {}
    if "GSUB" not in font:
        return mapping
    gsub = font["GSUB"].table
    if not gsub.FeatureList or not gsub.LookupList:
        return mapping
    indices: list[int] = []
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == feature_tag and fr.Feature:
            indices.extend(fr.Feature.LookupListIndex)
    for idx in sorted(set(indices)):
        if idx >= len(gsub.LookupList.Lookup):
            continue
        lk = gsub.LookupList.Lookup[idx]
        for st in lk.SubTable:
            if lk.LookupType == 7:
                st = st.ExtSubTable
            if hasattr(st, "mapping") and isinstance(st.mapping, dict):
                mapping.update(st.mapping)
    return mapping


def get_effective_vert_variants(
    font: TTFont,
    ctx_vert_map: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """
    合并原字体既有的 vert / vrt2 替换映射与本次修字流水线新建的 ctx_vert_map，
    返回 {原横排字形名: [去重后的竖排变体字形名列表]}。
    """
    merged: dict[str, list[str]] = {}
    sources = (
        read_single_subst_map(font, "vert"),
        read_single_subst_map(font, "vrt2"),
        ctx_vert_map or {},
    )
    for src in sources:
        for base_g, vert_g in src.items():
            if not vert_g or vert_g == base_g:
                continue
            bucket = merged.setdefault(base_g, [])
            if vert_g not in bucket:
                bucket.append(vert_g)
    return merged


def read_ligature_map(font: TTFont, feature_tag: str = "dlig") -> dict[tuple[str, ...], str]:
    ligs: dict[tuple[str, ...], str] = {}
    if "GSUB" not in font:
        return ligs
    gsub = font["GSUB"].table
    if not gsub.FeatureList or not gsub.LookupList:
        return ligs
    indices: list[int] = []
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == feature_tag and fr.Feature:
            indices.extend(fr.Feature.LookupListIndex)
    for idx in sorted(set(indices)):
        if idx >= len(gsub.LookupList.Lookup):
            continue
        lk = gsub.LookupList.Lookup[idx]
        for st in lk.SubTable:
            if lk.LookupType == 7:
                st = st.ExtSubTable
            if hasattr(st, "ligatures") and isinstance(st.ligatures, dict):
                for first_g, lig_list in st.ligatures.items():
                    for lig in lig_list:
                        seq = (first_g, *lig.Component)
                        ligs[seq] = lig.LigGlyph
    return ligs


def count_feature_entries(font: TTFont, table_tag: str, feature_tag: str) -> int:
    if table_tag not in font:
        return 0
    tbl = font[table_tag].table
    if not tbl.FeatureList or not tbl.LookupList:
        return 0
    indices: set[int] = set()
    for fr in tbl.FeatureList.FeatureRecord:
        if fr.FeatureTag == feature_tag and fr.Feature:
            indices.update(fr.Feature.LookupListIndex)
    total = 0
    for idx in indices:
        if idx >= len(tbl.LookupList.Lookup):
            continue
        lk = tbl.LookupList.Lookup[idx]
        for st in lk.SubTable:
            if (table_tag == "GSUB" and lk.LookupType == 7) or (table_tag == "GPOS" and lk.LookupType == 9):
                st = st.ExtSubTable
            if hasattr(st, "mapping"):
                total += len(st.mapping)
            elif hasattr(st, "ligatures"):
                total += sum(len(v) for v in st.ligatures.values())
            elif hasattr(st, "Coverage") and getattr(st, "Coverage", None):
                total += len(st.Coverage.glyphs)
    return total


def _append_lookup_to_list(tbl: Any, lookup_obj: otTables.Lookup) -> int:
    tbl.LookupList.Lookup.append(lookup_obj)
    idx = len(tbl.LookupList.Lookup) - 1
    tbl.LookupList.LookupCount = len(tbl.LookupList.Lookup)
    return idx


def _append_feature_lookups_and_rebuild_scripts(
    tbl: Any,
    tag_to_new_lookups: dict[str, list[int]],
) -> None:
    """
    只追加新 Lookup 索引到对应 FeatureTag（若无该 FeatureRecord 则新建）；
    随后按 FeatureTag 字母升序排列 FeatureList，并重映射 DFLT/cyrl/grek/hani/kana/latn 6 个脚本。
    """
    if not tag_to_new_lookups:
        return

    # 1. 保存原有 FeatureRecord 对象身份对应的 tag 与索引映射，支持多个同 tag FeatureRecord 保留
    orig_records = list(tbl.FeatureList.FeatureRecord)
    new_records_added: dict[str, otTables.FeatureRecord] = {}

    for tag, new_indices in tag_to_new_lookups.items():
        if not new_indices:
            continue
        matching = [fr for fr in orig_records if fr.FeatureTag == tag]
        if matching:
            for fr in matching:
                if fr.Feature is None:
                    fr.Feature = otTables.Feature()
                    fr.Feature.FeatureParams = None
                    fr.Feature.LookupListIndex = []
                existing = list(fr.Feature.LookupListIndex)
                for li in new_indices:
                    if li not in existing:
                        existing.append(li)
                fr.Feature.LookupListIndex = existing
                fr.Feature.LookupCount = len(existing)
        else:
            fr = otTables.FeatureRecord()
            fr.FeatureTag = tag
            fr.Feature = otTables.Feature()
            fr.Feature.FeatureParams = None
            fr.Feature.LookupListIndex = list(dict.fromkeys(new_indices))
            fr.Feature.LookupCount = len(fr.Feature.LookupListIndex)
            orig_records.append(fr)
            new_records_added[tag] = fr

    # 2. 按 FeatureTag 字母升序排列 FeatureList，并记录旧位置 -> 新位置映射（按对象 id）
    sorted_records = sorted(orig_records, key=lambda r: r.FeatureTag)
    id_to_new_idx = {id(fr): idx for idx, fr in enumerate(sorted_records)}
    old_idx_to_new_idx: dict[int, int] = {}
    for old_i, fr in enumerate(tbl.FeatureList.FeatureRecord):
        old_idx_to_new_idx[old_i] = id_to_new_idx[id(fr)]

    tbl.FeatureList.FeatureRecord = sorted_records
    tbl.FeatureList.FeatureCount = len(sorted_records)

    # 3. 更新已有 ScriptRecord 中的 FeatureIndex 映射，并确保 6 个目标脚本都挂接新创建的 Feature
    added_new_indices = [id_to_new_idx[id(fr)] for fr in new_records_added.values()]
    existing_scripts = {sr.ScriptTag: sr for sr in tbl.ScriptList.ScriptRecord}

    for sr in tbl.ScriptList.ScriptRecord:
        if sr.Script is None:
            continue
        if sr.Script.DefaultLangSys is not None:
            ls = sr.Script.DefaultLangSys
            remapped = [old_idx_to_new_idx[i] for i in ls.FeatureIndex if i in old_idx_to_new_idx]
            if sr.ScriptTag in ALL_TARGET_SCRIPTS:
                remapped.extend(added_new_indices)
            ls.FeatureIndex = sorted(set(remapped))
            ls.FeatureCount = len(ls.FeatureIndex)
        for lr in getattr(sr.Script, "LangSysRecord", []) or []:
            if lr.LangSys is not None:
                remapped = [old_idx_to_new_idx[i] for i in lr.LangSys.FeatureIndex if i in old_idx_to_new_idx]
                if sr.ScriptTag in ALL_TARGET_SCRIPTS:
                    remapped.extend(added_new_indices)
                lr.LangSys.FeatureIndex = sorted(set(remapped))
                lr.LangSys.FeatureCount = len(lr.LangSys.FeatureIndex)

    # 4. 补全缺失的目标脚本（DFLT / cyrl / grek / hani / kana / latn）
    all_target_feature_indices = sorted({
        id_to_new_idx[id(fr)]
        for fr in sorted_records
        if fr.FeatureTag in tag_to_new_lookups or any(fr.FeatureTag == t for t in tag_to_new_lookups)
    })
    # 从 DFLT（若有）继承原有全部特性索引 + 新增索引
    dflt_sr = existing_scripts.get("DFLT")
    base_indices: list[int] = []
    if dflt_sr and dflt_sr.Script and dflt_sr.Script.DefaultLangSys:
        base_indices = list(dflt_sr.Script.DefaultLangSys.FeatureIndex)

    for stag in ALL_TARGET_SCRIPTS:
        if stag not in existing_scripts:
            sr = otTables.ScriptRecord()
            sr.ScriptTag = stag
            sr.Script = otTables.Script()
            sr.Script.LangSysRecord = []
            sr.Script.LangSysCount = 0
            ls = otTables.LangSys()
            ls.LookupOrder = None
            ls.ReqFeatureIndex = 0xFFFF
            ls.FeatureIndex = sorted(set(base_indices) | set(all_target_feature_indices))
            ls.FeatureCount = len(ls.FeatureIndex)
            sr.Script.DefaultLangSys = ls
            tbl.ScriptList.ScriptRecord.append(sr)
            existing_scripts[stag] = sr

    tbl.ScriptList.ScriptRecord.sort(key=lambda r: r.ScriptTag)
    tbl.ScriptList.ScriptCount = len(tbl.ScriptList.ScriptRecord)


def _build_single_subst_lookup(font: TTFont, mapping: dict[str, str]) -> otTables.Lookup | None:
    if not mapping:
        return None
    builder = SingleSubstBuilder(font, None)
    builder.mapping.update(mapping)
    return builder.build()


def _build_alt_subst_lookup(font: TTFont, alternates: dict[str, list[str]]) -> otTables.Lookup | None:
    if not alternates:
        return None
    builder = AlternateSubstBuilder(font, None)
    builder.alternates.update(alternates)
    return builder.build()


def _build_ligature_lookup(font: TTFont, ligatures: dict[tuple[str, ...], str]) -> otTables.Lookup | None:
    if not ligatures:
        return None
    builder = LigatureSubstBuilder(font, None)
    # 严格按序列长度降序排列（5 -> 4 -> 3 -> 2）
    for seq in sorted(ligatures.keys(), key=lambda s: (-len(s), s)):
        builder.ligatures[seq] = ligatures[seq]
    return builder.build()


def apply_gsub_incremental(
    font: TTFont,
    vert_map: dict[str, str] | None = None,
    wave_liga_map: dict[tuple[str, ...], str] | None = None,
    fallback_vert_map: dict[str, str] | None = None,
    slant_map: dict[str, str] | None = None,
    dlig_map: dict[tuple[str, ...], str] | None = None,
    dlig_also_liga_map: dict[tuple[str, ...], str] | None = None,
) -> dict[str, int]:
    """
    严格按设计稿第六节的 Lookup 顺序增量写入 GSUB（绝不删除原有 Lookup）：
      1. vert / vrt2 基础竖排替换
      2. 波浪连字（同时挂入 liga 和 dlig）
      3. 兜底竖排替换（vert / vrt2）
      4. salt + ss01 斜感叹号替代
      5. ！？ 与斜叹号/长线连字（dlig，可选同时挂入 liga；索引一定大于第 4 步）
      6. aalt 追加候选（合并斜感叹号与 vert 候选）
    """
    has_any = any([vert_map, wave_liga_map, fallback_vert_map, slant_map, dlig_also_liga_map, dlig_map])
    if not has_any:
        return {"vert": 0, "liga": 0, "dlig": 0, "ss01": 0, "salt": 0, "aalt": 0}

    gsub = _ensure_ot_table(font, "GSUB")
    tag_lookups: dict[str, list[int]] = {}

    def add_tag(tag: str, idx: int) -> None:
        tag_lookups.setdefault(tag, []).append(idx)

    # 1. vert / vrt2 基础竖排替换
    if vert_map:
        lk1 = _build_single_subst_lookup(font, vert_map)
        if lk1 is not None:
            idx1 = _append_lookup_to_list(gsub, lk1)
            add_tag("vert", idx1)
            add_tag("vrt2", idx1)

    # 2. 波浪二合一连字（同时挂入 liga 与 dlig）
    if wave_liga_map:
        lk2 = _build_ligature_lookup(font, wave_liga_map)
        if lk2 is not None:
            idx2 = _append_lookup_to_list(gsub, lk2)
            add_tag("liga", idx2)
            add_tag("dlig", idx2)

    # 3. 兜底竖排替换
    if fallback_vert_map:
        lk3 = _build_single_subst_lookup(font, fallback_vert_map)
        if lk3 is not None:
            idx3 = _append_lookup_to_list(gsub, lk3)
            add_tag("vert", idx3)
            add_tag("vrt2", idx3)

    # 4. salt + ss01 斜感叹号替代（LookupType 1）
    if slant_map:
        lk4 = _build_single_subst_lookup(font, slant_map)
        if lk4 is not None:
            idx4 = _append_lookup_to_list(gsub, lk4)
            add_tag("salt", idx4)
            add_tag("ss01", idx4)

    # 5. ！？ 与斜叹号 / 长线连字（索引严格 > 第 4 步；also_liga 同时挂入 liga + dlig）
    also_liga_map = dict(dlig_also_liga_map or {})
    pure_dlig_map = {k: v for k, v in (dlig_map or {}).items() if k not in also_liga_map}
    if also_liga_map:
        lk5a = _build_ligature_lookup(font, also_liga_map)
        if lk5a is not None:
            idx5a = _append_lookup_to_list(gsub, lk5a)
            add_tag("liga", idx5a)
            add_tag("dlig", idx5a)
    if pure_dlig_map:
        lk5b = _build_ligature_lookup(font, pure_dlig_map)
        if lk5b is not None:
            idx5b = _append_lookup_to_list(gsub, lk5b)
            add_tag("dlig", idx5b)

    # 6. aalt 追加候选（斜感叹号等单字替代）
    aalt_alts: dict[str, list[str]] = {}
    if slant_map:
        for k, v in slant_map.items():
            aalt_alts.setdefault(k, []).append(v)
    if aalt_alts:
        lk6 = _build_alt_subst_lookup(font, aalt_alts)
        if lk6 is not None:
            idx6 = _append_lookup_to_list(gsub, lk6)
            add_tag("aalt", idx6)

    _append_feature_lookups_and_rebuild_scripts(gsub, tag_lookups)
    return {
        "vert": len(vert_map or {}) + len(fallback_vert_map or {}),
        "liga": len(wave_liga_map or {}) + len(also_liga_map),
        "dlig": len(pure_dlig_map) + len(also_liga_map) + len(wave_liga_map or {}),
        "ss01": len(slant_map or {}),
        "salt": len(slant_map or {}),
        "aalt": len(aalt_alts),
    }


def apply_gpos_incremental(
    font: TTFont,
    vpal_map: dict[str, tuple[int, int]] | None = None,
    vhal_map: dict[str, tuple[int, int]] | None = None,
    vkrn_pairs: dict[tuple[str, str], int] | None = None,
) -> dict[str, int]:
    """增量追加 GPOS vpal / vhal / vkrn，不动原字体已有 GPOS Lookup。"""
    if not any([vpal_map, vhal_map, vkrn_pairs]):
        return {"vpal": 0, "vhal": 0, "vkrn": 0}

    gpos = _ensure_ot_table(font, "GPOS")
    tag_lookups: dict[str, list[int]] = {}

    for tag, mapping in (("vpal", vpal_map), ("vhal", vhal_map)):
        if mapping:
            spb = SinglePosBuilder(font, None)
            for gn, (yp, ya) in mapping.items():
                spb.mapping[gn] = buildValue({"YPlacement": int(yp), "YAdvance": int(ya)})
            lk = spb.build()
            idx = _append_lookup_to_list(gpos, lk)
            tag_lookups.setdefault(tag, []).append(idx)

    if vkrn_pairs:
        ppb = PairPosBuilder(font, None)
        for (g1, g2), ya in vkrn_pairs.items():
            ppb.glyphPairs[(g1, g2)] = (buildValue({"YAdvance": int(ya)}), buildValue({}))
        lk = ppb.build()
        idx = _append_lookup_to_list(gpos, lk)
        tag_lookups.setdefault("vkrn", []).append(idx)

    _append_feature_lookups_and_rebuild_scripts(gpos, tag_lookups)
    return {
        "vpal": len(vpal_map or {}),
        "vhal": len(vhal_map or {}),
        "vkrn": len(vkrn_pairs or {}),
    }
