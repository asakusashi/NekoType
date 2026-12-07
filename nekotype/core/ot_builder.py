"""
OpenType GSUB / GPOS 统一编译器（ot_builder）
- 保留字体原有的其他 OpenType 特性，不破坏既有 Lookup 索引
- 严格保证 GSUB 执行顺序：ss01 -> dlig -> vert（确保 ！？ 连字先于竖排替换执行）
- 同时注册 DFLT / hani / kana / latn 及 JAN / ZHS / ZHT 语言系统，确保 Photoshop 稳定生效
"""

from __future__ import annotations

from typing import Any

from fontTools.otlLib.builder import (
    LigatureSubstBuilder,
    PairPosBuilder,
    SinglePosBuilder,
    SingleSubstBuilder,
    buildValue,
)
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables

TARGET_SCRIPTS = ("DFLT", "hani", "kana", "latn")
TARGET_LANGS = ("JAN ", "ZHS ", "ZHT ")


def read_single_subst_map(font: TTFont, feature_tag: str) -> dict[str, str]:
    """读取字体 GSUB 中指定特性（如 vert / ss01）的全部单字替换映射。"""
    mapping: dict[str, str] = {}
    if "GSUB" not in font:
        return mapping
    gsub = font["GSUB"].table
    if not gsub.FeatureList or not gsub.LookupList:
        return mapping
    lk_indices: list[int] = []
    seen: set[int] = set()
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == feature_tag:
            for idx in fr.Feature.LookupListIndex:
                if idx not in seen and 0 <= idx < len(gsub.LookupList.Lookup):
                    seen.add(idx)
                    lk_indices.append(idx)
    for idx in sorted(lk_indices):
        lk = gsub.LookupList.Lookup[idx]
        for st in lk.SubTable:
            sub = st.ExtSubTable if lk.LookupType == 7 else st
            if hasattr(sub, "mapping") and sub.mapping:
                mapping.update(sub.mapping)
    return mapping


def read_ligature_map(font: TTFont, feature_tag: str = "dlig") -> dict[tuple[str, ...], str]:
    """读取字体 GSUB 中指定特性（如 dlig）的全部连字映射。"""
    mapping: dict[tuple[str, ...], str] = {}
    if "GSUB" not in font:
        return mapping
    gsub = font["GSUB"].table
    if not gsub.FeatureList or not gsub.LookupList:
        return mapping
    lk_indices: set[int] = set()
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == feature_tag:
            lk_indices.update(fr.Feature.LookupListIndex)
    for idx in sorted(lk_indices):
        if idx >= len(gsub.LookupList.Lookup):
            continue
        lk = gsub.LookupList.Lookup[idx]
        for st in lk.SubTable:
            sub = st.ExtSubTable if lk.LookupType == 7 else st
            if hasattr(sub, "ligatures") and sub.ligatures:
                for first_g, ligs in sub.ligatures.items():
                    for lig in ligs:
                        seq = (first_g,) + tuple(lig.Component)
                        mapping[seq] = lig.LigGlyph
    return mapping


def get_feature_tags(font: TTFont, table_tag: str) -> list[str]:
    if table_tag not in font:
        return []
    tbl = font[table_tag].table
    if not tbl.FeatureList:
        return []
    return sorted({fr.FeatureTag for fr in tbl.FeatureList.FeatureRecord})


def _ensure_ot_table(font: TTFont, tag: str) -> Any:
    if tag not in font:
        nt = newTable(tag)
        ot_cls = otTables.GSUB if tag == "GSUB" else otTables.GPOS
        t = ot_cls()
        t.Version = 0x00010000
        t.ScriptList = otTables.ScriptList()
        t.ScriptList.ScriptRecord = []
        t.FeatureList = otTables.FeatureList()
        t.FeatureList.FeatureRecord = []
        t.LookupList = otTables.LookupList()
        t.LookupList.Lookup = []
        nt.table = t
        font[tag] = nt
    t = font[tag].table
    if t.ScriptList is None:
        t.ScriptList = otTables.ScriptList()
        t.ScriptList.ScriptRecord = []
    if t.FeatureList is None:
        t.FeatureList = otTables.FeatureList()
        t.FeatureList.FeatureRecord = []
    if t.LookupList is None:
        t.LookupList = otTables.LookupList()
        t.LookupList.Lookup = []
    return t


def _set_managed_features(tbl: Any, managed: dict[str, list[int]]) -> None:
    """
    更新 FeatureList 与 ScriptList：
    - 移除旧的同名 managed 特性记录，仅保留非 managed 特性及其原脚本引用
    - 添加新的 managed 特性记录并按标签字典序排序
    - 确保 DFLT / hani / kana / latn 的默认语言及 JAN / ZHS / ZHT 都挂接这些新特性
    """
    old_records = list(tbl.FeatureList.FeatureRecord)
    managed_tags = set(managed.keys())

    # 收集每个 (script, lang) 原先引用的非 managed FeatureRecord 对象（用 id 跟踪）
    def make_langsys_stub() -> otTables.LangSys:
        ls = otTables.LangSys()
        ls.LookupOrder = None
        ls.ReqFeatureIndex = 0xFFFF
        ls.FeatureIndex = []
        return ls

    kept_records: list[otTables.FeatureRecord] = []
    old_idx_to_obj: dict[int, otTables.FeatureRecord] = {}
    for i, fr in enumerate(old_records):
        if fr.FeatureTag not in managed_tags:
            kept_records.append(fr)
            old_idx_to_obj[i] = fr

    # 新建 managed FeatureRecord
    new_managed_objs: list[otTables.FeatureRecord] = []
    for tag, lk_idxs in managed.items():
        if not lk_idxs:
            continue
        fr = otTables.FeatureRecord()
        fr.FeatureTag = tag
        feat = otTables.Feature()
        feat.FeatureParams = None
        feat.LookupListIndex = sorted(set(lk_idxs))
        feat.LookupCount = len(feat.LookupListIndex)
        fr.Feature = feat
        new_managed_objs.append(fr)

    all_records = kept_records + new_managed_objs
    all_records.sort(key=lambda r: r.FeatureTag)
    obj_to_new_idx = {id(fr): i for i, fr in enumerate(all_records)}
    new_managed_indices = sorted(obj_to_new_idx[id(fr)] for fr in new_managed_objs)

    tbl.FeatureList.FeatureRecord = all_records
    tbl.FeatureList.FeatureCount = len(all_records)

    # 现有脚本映射
    script_map: dict[str, otTables.Script] = {
        sr.ScriptTag: sr.Script for sr in tbl.ScriptList.ScriptRecord
    }

    def remap_langsys(ls: otTables.LangSys, add_managed: bool) -> None:
        remapped: set[int] = set()
        for old_i in ls.FeatureIndex:
            obj = old_idx_to_obj.get(old_i)
            if obj is not None:
                remapped.add(obj_to_new_idx[id(obj)])
        if add_managed:
            remapped.update(new_managed_indices)
        ls.FeatureIndex = sorted(remapped)
        ls.FeatureCount = len(ls.FeatureIndex)
        if ls.ReqFeatureIndex != 0xFFFF:
            req_obj = old_idx_to_obj.get(ls.ReqFeatureIndex)
            ls.ReqFeatureIndex = obj_to_new_idx[id(req_obj)] if req_obj is not None else 0xFFFF

    # 先重映射已有脚本
    for stag, script in script_map.items():
        add_m = True  # 所有现有脚本都挂接新特性，避免遗漏
        if script.DefaultLangSys is not None:
            remap_langsys(script.DefaultLangSys, add_m)
        for lr in script.LangSysRecord:
            remap_langsys(lr.LangSys, add_m)

    # 确保目标 CJK / DFLT 脚本存在
    for stag in TARGET_SCRIPTS:
        if stag not in script_map:
            sc = otTables.Script()
            sc.DefaultLangSys = make_langsys_stub()
            sc.DefaultLangSys.FeatureIndex = list(new_managed_indices)
            sc.DefaultLangSys.FeatureCount = len(new_managed_indices)
            sc.LangSysRecord = []
            sc.LangSysCount = 0
            script_map[stag] = sc
        else:
            sc = script_map[stag]
            if sc.DefaultLangSys is None:
                sc.DefaultLangSys = make_langsys_stub()
                sc.DefaultLangSys.FeatureIndex = list(new_managed_indices)
                sc.DefaultLangSys.FeatureCount = len(new_managed_indices)

        # 为 hani / kana 补充 JAN / ZHS / ZHT LangSys（DFLT 不加 LangSys 更符合 OpenType 规范）
        if stag in ("hani", "kana"):
            existing_langs = {lr.LangSysTag: lr.LangSys for lr in sc.LangSysRecord}
            base_feats = list(sc.DefaultLangSys.FeatureIndex) if sc.DefaultLangSys else list(new_managed_indices)
            for ltag in TARGET_LANGS:
                if ltag not in existing_langs:
                    ls = make_langsys_stub()
                    ls.FeatureIndex = sorted(set(base_feats) | set(new_managed_indices))
                    ls.FeatureCount = len(ls.FeatureIndex)
                    lr = otTables.LangSysRecord()
                    lr.LangSysTag = ltag
                    lr.LangSys = ls
                    sc.LangSysRecord.append(lr)
            sc.LangSysRecord.sort(key=lambda r: r.LangSysTag)
            sc.LangSysCount = len(sc.LangSysRecord)

    new_script_records: list[otTables.ScriptRecord] = []
    for stag in sorted(script_map.keys()):
        sr = otTables.ScriptRecord()
        sr.ScriptTag = stag
        sr.Script = script_map[stag]
        new_script_records.append(sr)
    tbl.ScriptList.ScriptRecord = new_script_records
    tbl.ScriptList.ScriptCount = len(new_script_records)


def apply_gsub_updates(
    font: TTFont,
    ss01_map: dict[str, str] | None = None,
    dlig_map: dict[tuple[str, ...], str] | None = None,
    vert_map: dict[str, str] | None = None,
    dlig_post_vert_map: dict[tuple[str, ...], str] | None = None,
) -> dict[str, int]:
    """
    将 ss01 / dlig / vert 写入 GSUB，严格保证 Lookup 顺序：
      1. ss01（替代感叹号等，同时注册 salt 方便 PS 字符面板选用）
      2. dlig（连字，内部按输入长度降序排列）
      3. vert（竖排字形替换）
      4. 可选 dlig_post_vert（如 竖波浪+竖波浪 -> 竖长波浪，兜底某些引擎先跑 vert 的情况）
    """
    valid_glyphs = set(font.getGlyphOrder())
    has_any = any([ss01_map, dlig_map, vert_map, dlig_post_vert_map])
    if not has_any:
        return {"ss01": 0, "dlig": 0, "vert": 0}

    gsub = _ensure_ot_table(font, "GSUB")
    lookups = gsub.LookupList.Lookup
    managed: dict[str, list[int]] = {}
    counts = {"ss01": 0, "dlig": 0, "vert": 0}

    # 1. ss01
    if ss01_map is not None:
        clean_ss01 = {k: v for k, v in ss01_map.items() if k in valid_glyphs and v in valid_glyphs and k != v}
        if clean_ss01:
            b = SingleSubstBuilder(font, None)
            b.mapping.update(clean_ss01)
            lk = b.build()
            idx = len(lookups)
            lookups.append(lk)
            managed["ss01"] = [idx]
            counts["ss01"] = len(clean_ss01)
        else:
            managed["ss01"] = []

    # 2. dlig（在 vert 之前！）
    dlig_indices: list[int] = []
    if dlig_map is not None:
        clean_dlig = {
            tuple(seq): out_g
            for seq, out_g in dlig_map.items()
            if len(seq) >= 2 and out_g in valid_glyphs and all(g in valid_glyphs for g in seq)
        }
        if clean_dlig:
            b = LigatureSubstBuilder(font, None)
            # 先按长度降序插入，并在 build 后再次确保每组按 ComponentCount 降序
            for seq in sorted(clean_dlig.keys(), key=lambda s: (-len(s), s)):
                b.ligatures[seq] = clean_dlig[seq]
            lk = b.build()
            for st in lk.SubTable:
                if hasattr(st, "ligatures"):
                    for first_g, lig_list in st.ligatures.items():
                        lig_list.sort(key=lambda l: -len(l.Component))
            idx = len(lookups)
            lookups.append(lk)
            dlig_indices.append(idx)
            counts["dlig"] += len(clean_dlig)

    # 3. vert（在 dlig 之后！）
    if vert_map is not None:
        clean_vert = {k: v for k, v in vert_map.items() if k in valid_glyphs and v in valid_glyphs and k != v}
        if clean_vert:
            b = SingleSubstBuilder(font, None)
            b.mapping.update(clean_vert)
            lk = b.build()
            idx = len(lookups)
            lookups.append(lk)
            managed["vert"] = [idx]
            counts["vert"] = len(clean_vert)
        else:
            managed["vert"] = []

    # 4. 可选竖排后兜底连字（例如两个已旋转的竖波浪连成竖长波浪）
    if dlig_post_vert_map:
        clean_post = {
            tuple(seq): out_g
            for seq, out_g in dlig_post_vert_map.items()
            if len(seq) >= 2 and out_g in valid_glyphs and all(g in valid_glyphs for g in seq)
        }
        if clean_post:
            b = LigatureSubstBuilder(font, None)
            for seq in sorted(clean_post.keys(), key=lambda s: (-len(s), s)):
                b.ligatures[seq] = clean_post[seq]
            lk = b.build()
            idx = len(lookups)
            lookups.append(lk)
            dlig_indices.append(idx)
            counts["dlig"] += len(clean_post)

    if dlig_map is not None or dlig_post_vert_map is not None:
        managed["dlig"] = dlig_indices

    gsub.LookupList.LookupCount = len(lookups)
    _set_managed_features(gsub, managed)
    return counts


def apply_gpos_updates(
    font: TTFont,
    vpal_map: dict[str, tuple[int, int]] | None = None,
    vhal_map: dict[str, tuple[int, int]] | None = None,
    vkrn_pairs: dict[tuple[str, str], int] | None = None,
) -> dict[str, int]:
    """
    将竖排定位特性写入 GPOS：
    - vpal_map: {glyph: (y_placement, y_advance)}  # 竖排比例松紧
    - vhal_map: {glyph: (y_placement, y_advance)}  # 标点半角化
    - vkrn_pairs: {(g1, g2): y_advance_delta_for_g1}  # 连续标点竖排紧排
    """
    valid_glyphs = set(font.getGlyphOrder())
    has_any = any([vpal_map, vhal_map, vkrn_pairs])
    if not has_any and "GPOS" not in font:
        return {"vpal": 0, "vhal": 0, "vkrn": 0}
    if not has_any:
        return {"vpal": 0, "vhal": 0, "vkrn": 0}

    gpos = _ensure_ot_table(font, "GPOS")
    lookups = gpos.LookupList.Lookup
    managed: dict[str, list[int]] = {}
    counts = {"vpal": 0, "vhal": 0, "vkrn": 0}

    def add_single_pos(tag: str, mapping: dict[str, tuple[int, int]]) -> None:
        clean = {
            g: (int(yp), int(ya))
            for g, (yp, ya) in mapping.items()
            if g in valid_glyphs and (int(yp) != 0 or int(ya) != 0)
        }
        if not clean:
            managed[tag] = []
            return
        b = SinglePosBuilder(font, None)
        for g, (yp, ya) in clean.items():
            d: dict[str, int] = {}
            if yp != 0:
                d["YPlacement"] = yp
            if ya != 0:
                d["YAdvance"] = ya
            b.add_pos(None, g, buildValue(d))
        lk = b.build()
        idx = len(lookups)
        lookups.append(lk)
        managed[tag] = [idx]
        counts[tag] = len(clean)

    if vpal_map is not None:
        add_single_pos("vpal", vpal_map)
    if vhal_map is not None:
        add_single_pos("vhal", vhal_map)
    if vkrn_pairs is not None:
        clean_pairs = {
            (g1, g2): int(delta)
            for (g1, g2), delta in vkrn_pairs.items()
            if g1 in valid_glyphs and g2 in valid_glyphs and int(delta) != 0
        }
        if clean_pairs:
            b = PairPosBuilder(font, None)
            empty_val = buildValue({})
            for (g1, g2), delta in clean_pairs.items():
                b.addGlyphPair(None, g1, buildValue({"YAdvance": delta}), g2, empty_val)
            lk = b.build()
            idx = len(lookups)
            lookups.append(lk)
            managed["vkrn"] = [idx]
            counts["vkrn"] = len(clean_pairs)
        else:
            managed["vkrn"] = []

    gpos.LookupList.LookupCount = len(lookups)
    _set_managed_features(gpos, managed)
    return counts
