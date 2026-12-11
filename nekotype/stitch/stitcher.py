"""
拼字补字引擎（stitcher）
核心思路：同一款字体自己的字形就是最好的原料。
- 内置离线 cjkvi-ids 拆字表（支持左右 ⿰ 与 上下 ⿱）
- 反向索引同偏旁来源字，自动筛除当前字体没有的字
- 按 x / y 投影寻找最干净的空白分界带，自动绑定内孔轮廓避免孔洞错分
- 统一 4×4 = 16 个候选，整字压缩兜底放到末尾并标记
- 支持部件 A / 部件 B 切换微调（缩放 + 偏移）与粘连手动分组
- 预览不做布尔并集（毫秒级），写入一律做布尔并集 + 整数化 + 顺时针校验
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype import get_data_dir
from nekotype.shared.glyph_ops import (
    add_cmap_mapping,
    get_ink_projection,
    get_path_bounds,
    glyph_to_contours,
    glyph_to_path,
    path_to_svg_d,
    scale_path,
    translate_path,
    union_paths,
    unique_glyph_name,
    write_glyph_path,
)

IDC_ARITY = {
    "⿰": 2, "⿱": 2, "⿲": 3, "⿳": 3,
    "⿴": 2, "⿵": 2, "⿶": 2, "⿷": 2,
    "⿸": 2, "⿹": 2, "⿺": 2, "⿻": 2,
}


def parse_binary_ids(expr: str) -> tuple[str, str, str] | None:
    """
    解析二元 IDS 表达式，支持：
    - '⿰口馬' -> ('⿰', '口', '馬')
    - '⿱艹化' -> ('⿱', '艹', '化')
    - 简写两字 '口馬' -> ('⿰', '口', '馬')
    """
    s = expr.strip()
    if not s:
        return None
    if len(s) == 2 and s[0] not in IDC_ARITY:
        return ("⿰", s[0], s[1])
    if s[0] not in ("⿰", "⿱"):
        return None
    op = s[0]

    def consume(idx: int) -> tuple[str, int] | None:
        if idx >= len(s):
            return None
        ch = s[idx]
        if ch == "&":
            end = s.find(";", idx)
            if end == -1:
                return None
            return s[idx : end + 1], end + 1
        if ch in IDC_ARITY:
            need = IDC_ARITY[ch]
            cur = idx + 1
            for _ in range(need):
                sub = consume(cur)
                if sub is None:
                    return None
                _, cur = sub
            return s[idx:cur], cur
        return ch, idx + 1

    first = consume(1)
    if not first:
        return None
    part_a, nxt = first
    second = consume(nxt)
    if not second:
        return None
    part_b, end = second
    if end != len(s):
        return None
    return (op, part_a, part_b)


class IDSDatabase:
    """轻量离线 IDS 数据库与偏旁反向索引。"""

    def __init__(self) -> None:
        self.char_to_ids: dict[str, list[str]] = {}
        self.lr_left: dict[str, list[str]] = {}
        self.lr_right: dict[str, list[str]] = {}
        self.tb_top: dict[str, list[str]] = {}
        self.tb_bottom: dict[str, list[str]] = {}
        self._load()

    def _load(self) -> None:
        path = get_data_dir() / "ids_compact.tsv"
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                ch = parts[0]
                exprs = parts[1].split("|")
                self.char_to_ids[ch] = exprs
                for e in exprs:
                    parsed = parse_binary_ids(e)
                    if not parsed:
                        continue
                    op, a, b = parsed
                    if op == "⿰":
                        self.lr_left.setdefault(a, []).append(ch)
                        self.lr_right.setdefault(b, []).append(ch)
                    elif op == "⿱":
                        self.tb_top.setdefault(a, []).append(ch)
                        self.tb_bottom.setdefault(b, []).append(ch)

    def lookup(self, char: str) -> list[str]:
        return list(self.char_to_ids.get(char, []))

    def find_donors(self, op: str, side: str, component: str, cmap: dict[int, str], limit: int = 36) -> list[str]:
        if op == "⿰":
            pool = self.lr_left.get(component, []) if side == "a" else self.lr_right.get(component, [])
        else:
            pool = self.tb_top.get(component, []) if side == "a" else self.tb_bottom.get(component, [])
        found: list[str] = []
        seen: set[str] = set()
        for ch in pool:
            if ch in seen or len(ch) != 1:
                continue
            cp = ord(ch)
            if cp in cmap and 0x4E00 <= cp <= 0x9FFF:
                seen.add(ch)
                found.append(ch)
                if len(found) >= limit:
                    break
        if len(found) < limit:
            for ch in pool:
                if ch in seen or len(ch) != 1:
                    continue
                if ord(ch) in cmap:
                    seen.add(ch)
                    found.append(ch)
                    if len(found) >= limit:
                        break
        if len(component) == 1 and ord(component) in cmap and component not in seen:
            found.append(component)
        return found


@lru_cache(maxsize=1)
def get_ids_db() -> IDSDatabase:
    return IDSDatabase()


def _bbox_contains(outer: tuple[float, float, float, float], inner: tuple[float, float, float, float], pad: float = 2.0) -> bool:
    return (
        outer[0] - pad <= inner[0]
        and outer[1] - pad <= inner[1]
        and outer[2] + pad >= inner[2]
        and outer[3] + pad >= inner[3]
    )


def _group_holes_with_outers(contours: list[dict[str, Any]]) -> list[list[int]]:
    """将内孔轮廓绑定到最小外包围轮廓，防止切分偏旁时孔洞拆散。"""
    n = len(contours)
    if n == 0:
        return []
    areas = [abs(c["area"]) for c in contours]
    parent = [-1] * n
    for i in range(n):
        best_p = -1
        best_area = float("inf")
        bi = contours[i]["bbox"]
        for j in range(n):
            if i == j or areas[j] <= areas[i] * 1.05:
                continue
            if _bbox_contains(contours[j]["bbox"], bi, pad=3.0) and areas[j] < best_area:
                best_area = areas[j]
                best_p = j
        parent[i] = best_p

    def root(x: int) -> int:
        while parent[x] != -1:
            x = parent[x]
        return x

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())


def find_best_split(font: TTFont, glyph_name: str, op: str = "⿰") -> dict[str, Any]:
    """在字形中寻找最佳偏旁分界线（x 轴用于 ⿰，y 轴用于 ⿱）。"""
    upem = float(font["head"].unitsPerEm)
    contours = glyph_to_contours(font, glyph_name)
    if not contours:
        return {
            "split_pos": 0.45,
            "split_coord": 0.45 * upem,
            "gap_width": 0.0,
            "clean": False,
            "sticky": True,
            "indices_a": [],
            "indices_b": [],
            "contours_count": 0,
        }

    full_path = glyph_to_path(font, glyph_name)
    fb = get_path_bounds(full_path) or (0.0, -0.12 * upem, upem, 0.88 * upem)

    axis = "x" if op == "⿰" else "y"
    lo = fb[0] if axis == "x" else fb[1]
    hi = fb[2] if axis == "x" else fb[3]
    span_len = max(hi - lo, 1.0)

    groups = _group_holes_with_outers(contours)
    if len(groups) == 1:
        mid = lo + span_len * (0.42 if op == "⿰" else 0.55)
        all_idx = sorted(groups[0])
        return {
            "split_pos": round(mid / upem, 4),
            "split_coord": round(mid, 1),
            "gap_width": 0.0,
            "clean": False,
            "sticky": True,
            "indices_a": all_idx,
            "indices_b": [],
            "contours_count": len(contours),
        }

    group_spans: list[tuple[float, float, float, list[int]]] = []
    for g_idxs in groups:
        if axis == "x":
            g_lo = min(contours[i]["bbox"][0] for i in g_idxs)
            g_hi = max(contours[i]["bbox"][2] for i in g_idxs)
        else:
            g_lo = min(contours[i]["bbox"][1] for i in g_idxs)
            g_hi = max(contours[i]["bbox"][3] for i in g_idxs)
        group_spans.append((g_lo, g_hi, (g_lo + g_hi) / 2.0, g_idxs))

    search_lo = lo + span_len * 0.18
    search_hi = lo + span_len * 0.82
    pref_center = lo + span_len * (0.43 if op == "⿰" else 0.54)

    bins = 160
    hist = get_ink_projection(full_path, axis=axis, bins=bins, span=(lo, hi))
    best_gap: tuple[float, float, float] | None = None

    i = 0
    while i < bins:
        if hist[i] <= 0.01:
            j = i
            while j < bins and hist[j] <= 0.01:
                j += 1
            c0 = lo + (i / bins) * span_len
            c1 = lo + (j / bins) * span_len
            cmid = (c0 + c1) / 2.0
            if search_lo <= cmid <= search_hi:
                gw = (c1 - c0) * (1000.0 / upem)
                dist_pen = abs(cmid - pref_center) / span_len * 55.0
                sc = gw - dist_pen
                if best_gap is None or sc > best_gap[0]:
                    best_gap = (sc, cmid, gw)
            i = j
        else:
            i += 1

    if best_gap is not None:
        split_coord = best_gap[1]
        gap_w = best_gap[2]
        clean = True
    else:
        best_min = (float("inf"), pref_center)
        for b_idx in range(int(bins * 0.22), int(bins * 0.78)):
            coord = lo + ((b_idx + 0.5) / bins) * span_len
            val = (hist[max(0, b_idx - 1)] + hist[b_idx] * 2 + hist[min(bins - 1, b_idx + 1)]) / 4.0
            pen = abs(coord - pref_center) / span_len * 25.0
            score = val + pen
            if score < best_min[0]:
                best_min = (score, coord)
        split_coord = best_min[1]
        gap_w = 0.0
        clean = False

    idx_a: list[int] = []
    idx_b: list[int] = []
    crossing = 0
    for g_lo, g_hi, g_mid, g_idxs in group_spans:
        if g_lo < split_coord < g_hi and (min(split_coord - g_lo, g_hi - split_coord) > 0.045 * upem):
            crossing += 1
        if op == "⿰":
            (idx_a if g_mid <= split_coord else idx_b).extend(g_idxs)
        else:
            (idx_a if g_mid >= split_coord else idx_b).extend(g_idxs)

    if not idx_a or not idx_b:
        ordered = sorted(group_spans, key=lambda t: t[2], reverse=(op == "⿱"))
        idx_a = list(ordered[0][3])
        idx_b = [k for grp in ordered[1:] for k in grp[3]]
        clean = False

    idx_a.sort()
    idx_b.sort()
    return {
        "split_pos": round(split_coord / upem, 4),
        "split_coord": round(split_coord, 1),
        "gap_width": round(gap_w, 1),
        "clean": clean and crossing == 0,
        "sticky": (not clean) or (crossing > 0),
        "indices_a": idx_a,
        "indices_b": idx_b,
        "contours_count": len(contours),
    }


def _extract_part_path(font: TTFont, donor_char: str, indices: list[int]) -> pathops.Path:
    cmap = font.getBestCmap() or {}
    g = cmap.get(ord(donor_char))
    if not g:
        return pathops.Path()
    contours = glyph_to_contours(font, g)
    out = pathops.Path()
    pen = out.getPen()
    idx_set = set(indices)
    for c in contours:
        if c["index"] in idx_set:
            c["path"].draw(pen)
    return out


def _apply_part_tweak(path: pathops.Path, op: str, scale: float, offset_units: float, upem: float) -> pathops.Path:
    if len(path) == 0:
        return path
    scale = max(0.45, min(1.5, float(scale)))
    offset = float(offset_units) * (upem / 1000.0)
    b = get_path_bounds(path)
    if not b:
        return path
    pivot = ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)
    if op == "⿰":
        if abs(scale - 1.0) > 1e-3:
            path = scale_path(path, scale, 1.0, pivot=pivot)
        if abs(offset) > 0.1:
            path = translate_path(path, offset, 0.0)
    else:
        if abs(scale - 1.0) > 1e-3:
            path = scale_path(path, 1.0, scale, pivot=pivot)
        if abs(offset) > 0.1:
            path = translate_path(path, 0.0, offset)
    return path


def compose_stitched_path(
    font: TTFont,
    spec: dict[str, Any],
    do_union: bool = True,
) -> tuple[pathops.Path, dict[str, Any]]:
    """
    按拼字记录 spec 生成拼合后的路径（支持 A/B 各自缩放偏移，预览不求并集，写入一律求并集）。
    """
    upem = float(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    op = "⿱" if spec.get("op") == "⿱" else "⿰"
    da = spec.get("donor_a", "")
    db = spec.get("donor_b", "")
    if len(da) != 1 or len(db) != 1 or ord(da) not in cmap or ord(db) not in cmap:
        return pathops.Path(), {"ok": False, "error": "来源字不在当前字体中"}

    ga, gb = cmap[ord(da)], cmap[ord(db)]

    idx_a = spec.get("contours_a")
    idx_b = spec.get("contours_b")
    split_a_info = None
    split_b_info = None
    if idx_a is None:
        if spec.get("whole_a"):
            idx_a = [c["index"] for c in glyph_to_contours(font, ga)]
        else:
            split_a_info = find_best_split(font, ga, op)
            idx_a = split_a_info["indices_a"]
    if idx_b is None:
        if spec.get("whole_b"):
            idx_b = [c["index"] for c in glyph_to_contours(font, gb)]
        else:
            split_b_info = find_best_split(font, gb, op)
            idx_b = split_b_info["indices_b"]

    pa = _extract_part_path(font, da, idx_a)
    pb = _extract_part_path(font, db, idx_b)

    if spec.get("whole_a") and len(pa) > 0:
        ba = get_path_bounds(pa)
        if ba:
            if op == "⿰":
                pa = scale_path(pa, 0.44, 0.96, pivot=(ba[0], (ba[1] + ba[3]) / 2.0))
            else:
                pa = scale_path(pa, 0.96, 0.44, pivot=((ba[0] + ba[2]) / 2.0, ba[3]))
    if spec.get("whole_b") and len(pb) > 0:
        bb = get_path_bounds(pb)
        if bb:
            if op == "⿰":
                pb = scale_path(pb, 0.54, 0.96, pivot=(bb[2], (bb[1] + bb[3]) / 2.0))
            else:
                pb = scale_path(pb, 0.96, 0.54, pivot=((bb[0] + bb[2]) / 2.0, bb[1]))

    pa = _apply_part_tweak(
        pa,
        op,
        float(spec.get("scale_a", 1.0)),
        float(spec.get("offset_a", 0.0)),
        upem,
    )
    pb = _apply_part_tweak(
        pb,
        op,
        float(spec.get("scale_b", 1.0)),
        float(spec.get("offset_b", 0.0)),
        upem,
    )

    merged = union_paths([pa, pb], simplify=do_union)
    return merged, {
        "ok": True,
        "svg_a": path_to_svg_d(pa),
        "svg_b": path_to_svg_d(pb),
        "svg_merged": path_to_svg_d(merged),
        "indices_a": idx_a,
        "indices_b": idx_b,
        "split_a": split_a_info["split_coord"] if split_a_info else spec.get("split_a"),
        "split_b": split_b_info["split_coord"] if split_b_info else spec.get("split_b"),
    }


def generate_candidates(
    font: TTFont,
    target_char: str,
    ids_override: str | None = None,
) -> dict[str, Any]:
    """
    为目标缺字生成统一 4×4 = 16 个拼字候选：
    - 统一一套权重，取消双套规则
    - 整字压缩兜底放到末尾并标注 whole_fallback=True
    """
    upem = float(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    db = get_ids_db()

    exists_in_font = len(target_char) == 1 and ord(target_char) in cmap
    existing_glyph: dict[str, Any] | None = None
    if exists_in_font:
        ex_g = cmap[ord(target_char)]
        existing_glyph = {
            "char": target_char,
            "svg_d": path_to_svg_d(glyph_to_path(font, ex_g)),
        }

    all_ids = db.lookup(target_char)
    ids_expr = (ids_override or "").strip()
    if not ids_expr:
        ids_expr = all_ids[0] if all_ids else ""

    parsed = parse_binary_ids(ids_expr) if ids_expr else None
    if not parsed:
        return {
            "char": target_char,
            "exists_in_font": exists_in_font,
            "existing_glyph": existing_glyph,
            "upem": upem,
            "ids": ids_expr,
            "ids_options": all_ids,
            "supported": False,
            "message": "该字暂不是「左右」或「上下」二元结构，你可以直接选择「左右」/「上下」并填入两个包含对应偏旁的参考字来拼。",
            "donors_a": [],
            "donors_b": [],
            "candidates": [],
        }

    op, part_a, part_b = parsed
    top_k = 4

    raw_a = db.find_donors(op, "a", part_a, cmap, limit=30)
    raw_b = db.find_donors(op, "b", part_b, cmap, limit=30)

    def eval_donors(pool: list[str], component: str) -> list[dict[str, Any]]:
        scored: list[dict[str, Any]] = []
        for ch in pool:
            if ch == target_char:
                continue
            g = cmap.get(ord(ch))
            if not g:
                continue
            is_whole = (ch == component)
            if is_whole:
                cs = glyph_to_contours(font, g)
                scored.append({
                    "char": ch,
                    "whole": True,
                    "split_pos": 0.44 if op == "⿰" else 0.56,
                    "split_coord": (0.44 if op == "⿰" else 0.56) * upem,
                    "gap_width": 0.0,
                    "clean": True,
                    "sticky": False,
                    "indices_a": [c["index"] for c in cs],
                    "indices_b": [c["index"] for c in cs],
                    "quality": -30.0,
                })
                continue
            sp = find_best_split(font, g, op)
            q = (40.0 if sp["clean"] else 0.0) + min(sp["gap_width"], 65.0)
            scored.append({
                "char": ch,
                "whole": False,
                **sp,
                "quality": q,
            })
        scored.sort(key=lambda d: (1 if d["whole"] else 0, -d["quality"]))
        return scored[: max(top_k + 4, 8)]

    donors_a = eval_donors(raw_a, part_a)
    donors_b = eval_donors(raw_b, part_b)

    normal_pairs: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    fallback_pairs: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for da in donors_a[: top_k + 3]:
        for db_item in donors_b[: top_k + 3]:
            diff_u = abs(da["split_pos"] - db_item["split_pos"]) * 1000.0
            score = (da["quality"] + db_item["quality"]) * 0.5 - diff_u * 1.6
            if da["whole"] or db_item["whole"]:
                fallback_pairs.append((score - 60.0, da, db_item))
            else:
                normal_pairs.append((score, da, db_item))

    normal_pairs.sort(key=lambda t: -t[0])
    fallback_pairs.sort(key=lambda t: -t[0])
    # 正常偏旁切分在前，整字压缩兜底放到末尾
    ordered_pairs = (normal_pairs + fallback_pairs)[:16]

    candidates: list[dict[str, Any]] = []
    for rank, (_score, da, db_item) in enumerate(ordered_pairs):
        spec = {
            "op": op,
            "donor_a": da["char"],
            "donor_b": db_item["char"],
            "whole_a": da["whole"],
            "whole_b": db_item["whole"],
            "contours_a": da["indices_a"],
            "contours_b": db_item["indices_b"],
            "scale_a": 1.0,
            "offset_a": 0.0,
            "scale_b": 1.0,
            "offset_b": 0.0,
        }
        _, info = compose_stitched_path(font, spec, do_union=False)
        if not info.get("ok"):
            continue
        is_whole_fallback = bool(da["whole"] or db_item["whole"])
        candidates.append({
            "rank": rank + 1,
            "op": op,
            "donor_a": da["char"],
            "donor_b": db_item["char"],
            "whole_a": da["whole"],
            "whole_b": db_item["whole"],
            "whole_fallback": is_whole_fallback,
            "split_a": da["split_coord"],
            "split_b": db_item["split_coord"],
            "sticky": bool(da["sticky"] or db_item["sticky"]),
            "indices_a": da["indices_a"],
            "indices_b": db_item["indices_b"],
            "svg_a": info["svg_a"],
            "svg_b": info["svg_b"],
        })

    return {
        "char": target_char,
        "exists_in_font": exists_in_font,
        "existing_glyph": existing_glyph,
        "ids": f"{op}{part_a}{part_b}",
        "op": op,
        "part_a": part_a,
        "part_b": part_b,
        "ids_options": all_ids,
        "supported": True,
        "upem": upem,
        "donors_a": [d["char"] for d in donors_a],
        "donors_b": [d["char"] for d in donors_b],
        "candidates": candidates,
        "message": "" if candidates else "当前字体缺少可直接切分的同结构参考字，可在上方手动填写包含对应偏旁的字来拼。",
    }


def inspect_donor_contours(font: TTFont, donor_char: str, op: str = "⿰") -> dict[str, Any]:
    """返回单个来源字的全部独立轮廓 SVG 与包围盒（供偏旁粘连时手动点选切换归属）。"""
    cmap = font.getBestCmap() or {}
    upem = float(font["head"].unitsPerEm)
    if len(donor_char) != 1 or ord(donor_char) not in cmap:
        return {"ok": False, "char": donor_char, "contours": []}
    g = cmap[ord(donor_char)]
    contours = glyph_to_contours(font, g)
    split_info = find_best_split(font, g, op)
    return {
        "ok": True,
        "char": donor_char,
        "upem": upem,
        "split": split_info,
        "contours": [
            {
                "index": c["index"],
                "bbox": [round(v, 1) for v in c["bbox"]],
                "cx": round(c["cx"], 1),
                "cy": round(c["cy"], 1),
                "svg_d": c["svg_d"],
            }
            for c in contours
        ],
    }


def apply_stitches(
    font: TTFont,
    stitches: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """
    将已确认的所有拼字写入字体：
    - 新字形只追加到 glyphOrder 末尾
    - 若目标码位已存在，默认跳过绝不覆盖；仅 allow_replace=True 时新建字形并重映射该码位
    - 继承来源字 A 的 hmtx / vmtx / hdmx / LTSH，不做其他表重写
    """
    if not stitches:
        return {
            "applied": 0,
            "skipped": [],
            "added_glyphs": [],
            "replaced_codepoints": set(),
        }

    existing_cmap = dict(font.getBestCmap() or {})
    applied = 0
    skipped: list[str] = []
    added_glyphs: list[str] = []
    replaced_codepoints: set[int] = set()

    for target_ch, spec in stitches.items():
        if len(target_ch) != 1:
            continue
        cp = ord(target_ch)
        already_exists = cp in existing_cmap
        allow_replace = bool(spec.get("allow_replace", False))
        if already_exists and not allow_replace:
            skipped.append(target_ch)
            continue

        merged_p, info = compose_stitched_path(font, spec, do_union=True)
        if not info.get("ok") or len(merged_p) == 0:
            skipped.append(target_ch)
            continue

        donor_a = spec.get("donor_a", "")
        donor_glyph = existing_cmap.get(ord(donor_a)) if len(donor_a) == 1 else None

        base_name = f"uni{cp:04X}" if cp <= 0xFFFF else f"u{cp:04X}"
        cand_name = f"{base_name}_rep" if already_exists else base_name
        dst = unique_glyph_name(font, cand_name)

        actual_name = write_glyph_path(
            font,
            dst,
            merged_p,
            donor_glyph_name=donor_glyph,
        )
        add_cmap_mapping(font, cp, actual_name)
        added_glyphs.append(actual_name)
        if already_exists:
            replaced_codepoints.add(cp)
        applied += 1

    return {
        "applied": applied,
        "skipped": skipped,
        "added_glyphs": added_glyphs,
        "replaced_codepoints": replaced_codepoints,
    }


def extract_missing_from_text(
    font: TTFont,
    text: str,
    already_stitched: set[str] | None = None,
) -> list[dict[str, Any]]:
    """从粘贴的台词中扫描当前字体缺失的字符，附带拆字建议。"""
    cmap = font.getBestCmap() or {}
    db = get_ids_db()
    stitched = already_stitched or set()
    seen: set[str] = set()
    result: list[dict[str, Any]] = []

    for ch in text:
        if ch.isspace() or ch in seen:
            continue
        seen.add(ch)
        cp = ord(ch)
        if cp < 0x20:
            continue
        if cp not in cmap:
            exprs = db.lookup(ch)
            parsed = parse_binary_ids(exprs[0]) if exprs else None
            result.append({
                "char": ch,
                "cp": f"U+{cp:04X}",
                "ids": exprs[0] if exprs else "",
                "op": parsed[0] if parsed else "",
                "part_a": parsed[1] if parsed else "",
                "part_b": parsed[2] if parsed else "",
                "can_stitch": parsed is not None,
                "stitched": ch in stitched,
            })
    return result
