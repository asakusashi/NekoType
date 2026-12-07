"""
模块 4：拼字补字引擎（stitcher）
核心思路：同一款字体自己的字形就是最好的原料。
- 内置离线 cjkvi-ids 拆字表（支持左右 ⿰ 与 上下 ⿱）
- 反向索引同偏旁来源字，自动筛除当前字体没有的字
- 按 x / y 投影寻找最干净的空白分界带，自动绑定内孔轮廓避免孔洞错分
- 候选按分界线接近度排序（标准严格 4×4=16，手写宽松 5×5=25）
- 支持偏旁粘连时手动勾选/框选轮廓分组
- 两个微调滑块：第二部件「缩放」「偏移」（⿰ 为水平，⿱ 为垂直）
- 使用 skia-pathops 做布尔并集，写回 TTF 并自动继承竖排度量
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import pathops
from fontTools.ttLib import TTFont

from nekotype import get_data_dir
from nekotype.core.glyph_ops import (
    add_cmap_mapping,
    get_glyph_bounds,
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
        # 优先常用基本区汉字（4E00..9FFF）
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
        # 若该部件本身就是独立汉字且存在于字体中，放到候选末尾作为兜底参考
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
    """
    将轮廓分组：把内孔轮廓（完全被另一个外轮廓包围且面积更小）绑定到最小的外包围轮廓。
    这样切分偏旁时，「口」「日」「馬」的内孔永远不会跟外框拆散。
    """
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
            if i == j:
                continue
            if areas[j] <= areas[i] * 1.05:
                continue
            if _bbox_contains(contours[j]["bbox"], bi, pad=3.0):
                if areas[j] < best_area:
                    best_area = areas[j]
                    best_p = j
        parent[i] = best_p

    # 找顶层祖先
    def root(x: int) -> int:
        while parent[x] != -1:
            x = parent[x]
        return x

    groups: dict[int, list[int]] = {}
    for i in range(n):
        r = root(i)
        groups.setdefault(r, []).append(i)
    return list(groups.values())


def find_best_split(
    font: TTFont,
    glyph_name: str,
    op: str = "⿰",
) -> dict[str, Any]:
    """
    在字形中寻找最佳偏旁分界线（x 轴用于 ⿰，y 轴用于 ⿱）。
    返回：
      - split_pos: 归一化分界位置（相对 UPEM）
      - split_coord: 字体坐标系分界位置
      - gap_width: 空白带宽度（单位：1000 UPEM 等效）
      - clean: 是否完全无轮廓跨越分界线
      - sticky: 是否疑似偏旁粘连
      - indices_a / indices_b: 自动分出的轮廓索引列表
      - contours_count: 总轮廓数
    """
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
    fb = get_path_bounds(full_path)
    if not fb:
        fb = (0.0, -0.12 * upem, upem, 0.88 * upem)

    axis = "x" if op == "⿰" else "y"
    lo = fb[0] if axis == "x" else fb[1]
    hi = fb[2] if axis == "x" else fb[3]
    span_len = max(hi - lo, 1.0)

    groups = _group_holes_with_outers(contours)
    # 若只有 1 个连通外轮廓组，说明明显粘连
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

    # 计算每个轮廓组在 axis 上的区间 [g_lo, g_hi]
    group_spans: list[tuple[float, float, float, list[int]]] = []
    for g_idxs in groups:
        if axis == "x":
            g_lo = min(contours[i]["bbox"][0] for i in g_idxs)
            g_hi = max(contours[i]["bbox"][2] for i in g_idxs)
        else:
            g_lo = min(contours[i]["bbox"][1] for i in g_idxs)
            g_hi = max(contours[i]["bbox"][3] for i in g_idxs)
        group_spans.append((g_lo, g_hi, (g_lo + g_hi) / 2.0, g_idxs))

    # 1. 优先在轮廓组区间里找完全空白的竖带 / 横带（范围限制在字形 18%..82%）
    # 对于 ⿰，左部通常在 20%~68%；对于 ⿱，上下分界通常在 25%~78%
    search_lo = lo + span_len * 0.18
    search_hi = lo + span_len * 0.82
    pref_center = lo + span_len * (0.43 if op == "⿰" else 0.54)

    # 用投影直方图找最宽零密度带
    bins = 160
    hist = get_ink_projection(full_path, axis=axis, bins=bins, span=(lo, hi))
    best_gap: tuple[float, float, float] | None = None  # (score, mid_coord, gap_w)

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
                # 综合空白宽度与靠近典型偏旁比例的得分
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
        # 2. 没有完全空白带时，选投影密度最低且左右/上下两侧都有轮廓组的位置
        best_min = (float("inf"), pref_center)
        for b_idx in range(int(bins * 0.22), int(bins * 0.78)):
            coord = lo + ((b_idx + 0.5) / bins) * span_len
            # 3-bin 平滑
            val = (hist[max(0, b_idx - 1)] + hist[b_idx] * 2 + hist[min(bins - 1, b_idx + 1)]) / 4.0
            pen = abs(coord - pref_center) / span_len * 25.0
            score = val + pen
            if score < best_min[0]:
                best_min = (score, coord)
        split_coord = best_min[1]
        gap_w = 0.0
        clean = False

    # 按组中心分配到 A / B：
    # ⿰: A=左 (cx <= split_coord), B=右 (cx > split_coord)
    # ⿱: A=上 (cy >= split_coord), B=下 (cy < split_coord)
    idx_a: list[int] = []
    idx_b: list[int] = []
    crossing = 0
    for g_lo, g_hi, g_mid, g_idxs in group_spans:
        if g_lo < split_coord < g_hi and (min(split_coord - g_lo, g_hi - split_coord) > 0.045 * upem):
            crossing += 1
        if op == "⿰":
            if g_mid <= split_coord:
                idx_a.extend(g_idxs)
            else:
                idx_b.extend(g_idxs)
        else:
            if g_mid >= split_coord:
                idx_a.extend(g_idxs)
            else:
                idx_b.extend(g_idxs)

    # 保证两侧都不空（若一侧空了，按组中心排序至少分出一个组）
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


def _extract_part_path(
    font: TTFont,
    donor_char: str,
    indices: list[int],
) -> pathops.Path:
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


def compose_stitched_path(
    font: TTFont,
    spec: dict[str, Any],
    do_union: bool = True,
) -> tuple[pathops.Path, dict[str, Any]]:
    """
    按拼字配方 spec 生成拼合后的路径：
      - op: '⿰'（左右）或 '⿱'（上下）
      - donor_a / donor_b: 来源字
      - contours_a / contours_b: 可选轮廓索引列表（省略则自动按投影切分）
      - scale_b: 第二部件缩放（0.5~1.4，默认 1.0）
      - offset_b: 第二部件偏移（以 1000 UPEM 为单位，⿰ 向右为正，⿱ 向上为正）
    """
    upem = float(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    op = spec.get("op", "⿰")
    da = spec.get("donor_a", "")
    db = spec.get("donor_b", "")
    if len(da) != 1 or len(db) != 1 or ord(da) not in cmap or ord(db) not in cmap:
        return pathops.Path(), {"ok": False, "error": "来源字不在当前字体中"}

    ga, gb = cmap[ord(da)], cmap[ord(db)]

    # 允许单字作为独立部件直接拼合（例如用户强行选了「口」+「馬」）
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

    scale_b = max(0.45, min(1.5, float(spec.get("scale_b", 1.0))))
    offset_b = float(spec.get("offset_b", 0.0)) * (upem / 1000.0)

    # 独立单字做偏旁时，若未手动指定缩放偏移，先粗略压缩到对应半格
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

    # 应用第二部件的两个微调滑块：缩放 + 偏移
    if len(pb) > 0:
        bb = get_path_bounds(pb)
        if bb:
            if op == "⿰":
                # 以右部件中心为轴做水平缩放 + 水平偏移
                pivot = ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)
                if abs(scale_b - 1.0) > 1e-3:
                    pb = scale_path(pb, scale_b, 1.0, pivot=pivot)
                if abs(offset_b) > 0.1:
                    pb = translate_path(pb, offset_b, 0.0)
            else:
                # 上下结构：以下部件中心为轴做垂直缩放 + 垂直偏移
                pivot = ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)
                if abs(scale_b - 1.0) > 1e-3:
                    pb = scale_path(pb, 1.0, scale_b, pivot=pivot)
                if abs(offset_b) > 0.1:
                    pb = translate_path(pb, 0.0, offset_b)

    use_union = do_union and bool(spec.get("union", True))
    merged = union_paths([pa, pb], simplify=use_union)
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
    profile: str = "standard",
) -> dict[str, Any]:
    """
    为目标缺字生成拼字候选网格：
    - 标准模式：分界线对齐严格排序，取前 4×4 = 16 个候选
    - 手写模式：放宽分界线与粘连门槛，取前 5×5 = 25 个候选供挑选
    """
    upem = float(font["head"].unitsPerEm)
    cmap = font.getBestCmap() or {}
    db = get_ids_db()

    all_ids = db.lookup(target_char)
    ids_expr = (ids_override or "").strip()
    if not ids_expr:
        ids_expr = all_ids[0] if all_ids else ""

    parsed = parse_binary_ids(ids_expr) if ids_expr else None
    if not parsed:
        return {
            "char": target_char,
            "exists_in_font": len(target_char) == 1 and ord(target_char) in cmap,
            "ids": ids_expr,
            "ids_options": all_ids,
            "supported": False,
            "message": "该字暂不是 ⿰(左右) 或 ⿱(上下) 二元结构，你可以手动输入如「⿰口馬」或「⿱艹化」来尝试拼字。",
            "donors_a": [],
            "donors_b": [],
            "candidates": [],
        }

    op, part_a, part_b = parsed
    is_hw = profile == "handwriting"
    top_k = 5 if is_hw else 4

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
                    "quality": -30.0,  # 独立单字仅作兜底
                })
                continue
            sp = find_best_split(font, g, op)
            # 单字切分质量分
            q = (40.0 if sp["clean"] else (12.0 if is_hw else -10.0)) + min(sp["gap_width"], 65.0)
            scored.append({
                "char": ch,
                "whole": False,
                **sp,
                "quality": q,
            })
        scored.sort(key=lambda d: -d["quality"])
        return scored[: max(top_k + 3, 8)]

    donors_a = eval_donors(raw_a, part_a)
    donors_b = eval_donors(raw_b, part_b)

    # 组合并按分界线接近度排序
    pair_list: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for da in donors_a[: top_k + 2]:
        for db_item in donors_b[: top_k + 2]:
            diff_u = abs(da["split_pos"] - db_item["split_pos"]) * 1000.0
            # 手写模式大幅放宽分界线对齐权重，让更多不同手写形态露面
            diff_weight = 0.85 if is_hw else 2.2
            score = (da["quality"] + db_item["quality"]) * 0.5 - diff_u * diff_weight
            if da["whole"] or db_item["whole"]:
                score -= 60.0
            pair_list.append((score, da, db_item))

    pair_list.sort(key=lambda t: -t[0])
    max_cands = 25 if is_hw else 16

    candidates: list[dict[str, Any]] = []
    for rank, (score, da, db_item) in enumerate(pair_list[:max_cands]):
        spec = {
            "op": op,
            "donor_a": da["char"],
            "donor_b": db_item["char"],
            "whole_a": da["whole"],
            "whole_b": db_item["whole"],
            "contours_a": da["indices_a"],
            "contours_b": db_item["indices_b"],
            "scale_b": 1.0,
            "offset_b": 0.0,
            "union": False,  # 网格缩略图不做布尔并集以保证毫秒级响应
        }
        _, info = compose_stitched_path(font, spec, do_union=False)
        if not info.get("ok"):
            continue
        diff_u = round(abs(da["split_pos"] - db_item["split_pos"]) * 1000.0, 1)
        candidates.append({
            "rank": rank + 1,
            "op": op,
            "donor_a": da["char"],
            "donor_b": db_item["char"],
            "whole_a": da["whole"],
            "whole_b": db_item["whole"],
            "split_a": da["split_coord"],
            "split_b": db_item["split_coord"],
            "split_diff": diff_u,
            "sticky": da["sticky"] or db_item["sticky"],
            "indices_a": da["indices_a"],
            "indices_b": db_item["indices_b"],
            "svg_a": info["svg_a"],
            "svg_b": info["svg_b"],
            "score": round(score, 1),
        })

    return {
        "char": target_char,
        "exists_in_font": len(target_char) == 1 and ord(target_char) in cmap,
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
        "message": "" if candidates else "当前字体中缺少可提取偏旁的同结构来源字，可尝试手动输入其他来源字。",
    }


def inspect_donor_contours(font: TTFont, donor_char: str, op: str = "⿰") -> dict[str, Any]:
    """返回单个来源字的全部独立轮廓 SVG 与包围盒（供偏旁粘连时手动点选/框选分组）。"""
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
    vert_origin_y: float,
) -> dict[str, Any]:
    """将配方中已确认的所有拼字补字写入字体（自动写 cmap、hmtx、vmtx 统一 tsb）。"""
    if not stitches:
        return {"applied": 0, "skipped": []}
    upem = int(font["head"].unitsPerEm)
    applied = 0
    skipped: list[str] = []

    for target_ch, spec in stitches.items():
        if len(target_ch) != 1:
            continue
        merged_p, info = compose_stitched_path(font, spec, do_union=True)
        if not info.get("ok") or len(merged_p) == 0:
            skipped.append(target_ch)
            continue
        cp = ord(target_ch)
        gname = f"uni{cp:04X}" if cp <= 0xFFFF else f"u{cp:04X}"
        # 若原字体已有该字形，用唯一名以免误伤其他 cmap 引用
        existing_cmap = font.getBestCmap() or {}
        if cp in existing_cmap:
            dst = existing_cmap[cp]
        else:
            dst = unique_glyph_name(font, f"nk_{gname}")
        write_glyph_path(
            font,
            dst,
            merged_p,
            advance_width=upem,
            vert_advance=upem,
            vert_origin_y=vert_origin_y,
            simplify_before_write=bool(spec.get("union", True)),
        )
        add_cmap_mapping(font, cp, dst)
        applied += 1

    return {"applied": applied, "skipped": skipped}


def extract_missing_from_text(font: TTFont, text: str, already_stitched: set[str] | None = None) -> list[dict[str, Any]]:
    """台词批量模式：从一段汉化台词中提取当前字体缺失的字符，附带 IDS 拆字建议。"""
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
                "can_stitch": parsed is not None,
                "stitched": ch in stitched,
            })
    return result
