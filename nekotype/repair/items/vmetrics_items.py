"""
竖排度量修改项（5.1）：
- vm.create:    补建竖排度量表（仅在缺 vhea/vmtx 时可修）
- vm.vhea_sign: 修正 vhea 正负号
- vm.tsb:       统一竖排上边距（支持 scope: abnormal / all，基准线 hhea_mid / ink_center）
- vm.blank_adv: 修正空白字符（.notdef / 全角空格 / 半角空格）竖排步进
- vm.linegap:   横排行距归零（hhea.lineGap & OS/2.sTypoLineGap = 0）
- vm.recalc:    同步 vhea 统计值（仅开启了以上任意项或新增字形时运行）
"""

from __future__ import annotations

import struct
from typing import Any

from fontTools.ttLib import TTFont, newTable

from nekotype.repair.base import Finding, Footprint, RepairContext, RepairItem
from nekotype.shared.glyph_ops import get_glyph_bounds
from nekotype.shared.sfnt_check import _parse_loca_offsets


def _fast_scan_glyf_headers(font: TTFont) -> dict[str, tuple[bool, float | None]]:
    """
    O(1) 零解码开销批量提取 TrueType 每个字形的 (是否有墨迹, yMax)：
    TrueType glyf 头固定前 10 字节为 >hhhhh (numberOfContours, xMin, yMin, xMax, yMax)。
    """
    bboxes = _fast_scan_glyf_bboxes(font)
    return {gn: (bb is not None, bb[3] if bb is not None else None) for gn, bb in bboxes.items()}


def _fast_scan_glyf_bboxes(font: TTFont) -> dict[str, tuple[float, float, float, float] | None]:
    """
    O(1) 零解码开销批量提取 TrueType 每个字形的包围盒 (xMin, yMin, xMax, yMax)。
    """
    order = font.getGlyphOrder()
    if "glyf" in font and "loca" in font:
        glyf_bytes = font.getTableData("glyf")
        loca_bytes = font.getTableData("loca")
        offsets = _parse_loca_offsets(loca_bytes, int(font["head"].indexToLocFormat), len(order))
        if offsets is not None and len(offsets) >= len(order) + 1:
            res: dict[str, tuple[float, float, float, float] | None] = {}
            for gid, gn in enumerate(order):
                s, e = offsets[gid], offsets[gid + 1]
                if e - s < 10:
                    res[gn] = None
                else:
                    n_cont, xmin, ymin, xmax, ymax = struct.unpack_from(">hhhhh", glyf_bytes, s)
                    res[gn] = (float(xmin), float(ymin), float(xmax), float(ymax)) if n_cont != 0 else None
            return res

    res = {}
    for gn in order:
        res[gn] = get_glyph_bounds(font, gn)
    return res


def _glyph_ymax(font: TTFont, gn: str) -> float | None:
    if "glyf" in font:
        g = font["glyf"].get(gn)
        if g is None or g.numberOfContours == 0:
            return None
        if not hasattr(g, "yMax"):
            g.recalcBounds(font["glyf"])
        ym = getattr(g, "yMax", None)
        if ym is not None:
            return float(ym)
    b = get_glyph_bounds(font, gn)
    return float(b[3]) if b else None


def _has_ink(font: TTFont, gn: str) -> bool:
    if "glyf" in font:
        g = font["glyf"].get(gn)
        return g is not None and g.numberOfContours != 0
    return get_glyph_bounds(font, gn) is not None


class VmCreateItem(RepairItem):
    id = "vm.create"
    group = "竖排度量"
    title = "补建竖排度量表"
    what = "缺少 vhea / vmtx 时新建基础竖排度量表"
    why = "没有 vhea / vmtx 的字体在竖排排版软件中无法正确获取竖排步进与顶距"
    risk = "低"
    sample_text = "竖排测试「你好！」"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        missing = ("vhea" not in font) or ("vmtx" not in font)
        return Finding(
            need_fix=missing,
            already_exists=not missing,
            count=1 if missing else 0,
            summary="缺少 vhea / vmtx 竖排表，建议补建" if missing else "字体已包含 vhea / vmtx",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        fp = Footprint()
        if ("vhea" not in font) or ("vmtx" not in font):
            fp.may_add_tables |= {"vhea", "vmtx"}
            fp.tables |= {"vhea", "vmtx"}
        return fp

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        upem = int(font["head"].unitsPerEm)
        half = upem // 2
        created = []
        if "vhea" not in font:
            vh = newTable("vhea")
            vh.tableVersion = 0x00010000
            vh.ascent = half
            vh.descent = -(upem - half)
            vh.lineGap = 0
            vh.advanceHeightMax = upem
            vh.minTopSideBearing = 0
            vh.minBottomSideBearing = 0
            vh.yMaxExtent = upem
            vh.caretSlopeRise = 0
            vh.caretSlopeRun = 1
            vh.caretOffset = 0
            vh.reserved0 = vh.reserved1 = vh.reserved2 = vh.reserved3 = vh.reserved4 = 0
            vh.metricDataFormat = 0
            vh.numberOfVMetrics = len(font.getGlyphOrder())
            font["vhea"] = vh
            created.append("vhea")
        if "vmtx" not in font:
            vm = newTable("vmtx")
            vm.metrics = {gn: (upem, 0) for gn in font.getGlyphOrder()}
            font["vmtx"] = vm
            created.append("vmtx")
        ctx.item_notes[self.id] = {"created": created}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 与原字体一致 ✓"
        added = [t for t in diff.get("added_tables", []) if t in ("vhea", "vmtx")]
        if added:
            return f"已补建竖排表：{', '.join(added)}"
        return "原字体已有 vhea / vmtx，无需补建 ✓"


class VmVheaSignItem(RepairItem):
    id = "vm.vhea_sign"
    group = "竖排度量"
    title = "修正 vhea 正负号"
    what = "当 vhea 的 ascent 为非正数或 descent 为非负数时修正为规范正负号"
    why = "部分软件导出的 vhea 正负号写反，会导致竖排基线整体偏移半格"
    risk = "低"
    sample_text = "竖排基线「测试。」"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        if "vhea" not in font:
            return Finding(False, False, 0, "暂无 vhea 表（可先开启「补建竖排度量表」）")
        vh = font["vhea"]
        bad = (vh.ascent <= 0) or (vh.descent >= 0)
        return Finding(
            need_fix=bad,
            already_exists=True,
            count=1 if bad else 0,
            summary=f"vhea ascent={vh.ascent}, descent={vh.descent}" + ("（符号异常）" if bad else "（正常）"),
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        return Footprint(tables={"vhea"}, vhea_fields={"ascent", "descent"})

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if "vhea" not in font:
            return
        upem = int(font["head"].unitsPerEm)
        half = upem // 2
        vh = font["vhea"]
        if vh.ascent <= 0:
            vh.ascent = half
        if vh.descent > 0:
            vh.descent = -abs(int(vh.descent))
        elif vh.descent == 0:
            vh.descent = -(upem - half)

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · vhea.ascent/descent 与原字体一致 ✓"
        flds = [f for f in diff.get("changed_vhea_fields", []) if f in ("ascent", "descent")]
        if flds:
            return f"已修正 vhea 字段：{', '.join(flds)}"
        return "vhea 正负号原本已符合规范，未发生改动 ✓"


def _is_fullwidth_cjk_cp(cp: int) -> bool:
    return (
        0x3000 <= cp <= 0x30FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0xFE10 <= cp <= 0xFE6F
        or 0xFF01 <= cp <= 0xFF60
        or 0x2010 <= cp <= 0x203B
        or 0x2500 <= cp <= 0x257F
    )


class VmVadvItem(RepairItem):
    id = "vm.vadv"
    group = "竖排度量"
    title = "统一全角竖排步进（advanceHeight）"
    what = "将异常偏小、为 0 或偏大的全角汉字/假名/全角标点竖排高度统一校正为 1-em（UPEM），并修剪超限极值"
    why = "部分字体存在半数汉字 advanceHeight=0、半数=1200 或冒号/问号步进过小（如 359/738），导致竖排字距忽松忽紧或相互挤压"
    risk = "中"
    sample_text = "「你好，世界。」他说：真的吗？！"
    defaults = {
        "standard": {"enabled": False, "mode": "fullwidth_to_upem", "target_adv": 0},
        "handwriting": {"enabled": False, "mode": "fullwidth_to_upem", "target_adv": 0},
    }

    def _fullwidth_glyphs(self, font: TTFont) -> set[str]:
        upem = float(font["head"].unitsPerEm)
        cmap = font.getBestCmap() or {}
        hmtx = font["hmtx"].metrics
        fw: set[str] = set()
        for cp, gn in cmap.items():
            if _is_fullwidth_cjk_cp(cp):
                aw = float(hmtx.get(gn, (0, 0))[0])
                if aw >= 0.85 * upem:
                    fw.add(gn)
        return fw

    def _target_adv_map(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> dict[str, int]:
        if "vmtx" not in font:
            return {}
        upem = int(font["head"].unitsPerEm)
        target = int(cfg.get("target_adv") or 0) or upem
        mode = str(cfg.get("mode", "fullwidth_to_upem"))
        vm = font["vmtx"].metrics
        headers = ctx.font_cache.get("glyf_headers")
        if headers is None:
            headers = _fast_scan_glyf_headers(font)
            ctx.font_cache["glyf_headers"] = headers

        fw = self._fullwidth_glyphs(font)
        out: dict[str, int] = {}
        lo_fw = int(round(upem * 0.85))
        hi_fw = int(round(upem * 1.15))
        hi_outlier = int(round(upem * 1.6))

        for gn in font.getGlyphOrder():
            old_adv, _tsb = vm.get(gn, (upem, 0))
            has_ink, _ym = headers.get(gn, (False, None))
            is_fw = gn in fw
            if mode == "only_abnormal":
                if old_adv <= 0 and has_ink:
                    out[gn] = target
                elif is_fw and (old_adv < lo_fw or old_adv > hi_fw):
                    out[gn] = target
                elif old_adv > hi_outlier:
                    out[gn] = upem
            else:
                if is_fw:
                    if old_adv != target:
                        out[gn] = target
                elif has_ink and old_adv <= 0:
                    out[gn] = upem
                elif old_adv > hi_outlier:
                    out[gn] = upem
        if cfg.get("only_chars"):
            cmap = font.getBestCmap() or {}
            wanted = {cmap.get(ord(ch)) for ch in cfg["only_chars"] if len(ch) == 1}
            return {key: val for key, val in out.items() if key in wanted}
        return out

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        if "vmtx" not in font:
            return Finding(False, False, 0, "暂无 vmtx 表（需先补建竖排度量表）")
        upem = int(font["head"].unitsPerEm)
        vm = font["vmtx"].metrics
        fw = self._fullwidth_glyphs(font)
        headers = _fast_scan_glyf_headers(font)
        zero_cnt = 0
        mismatch_fw = 0
        outlier_cnt = 0
        lo_fw = int(round(upem * 0.85))
        hi_fw = int(round(upem * 1.15))
        hi_outlier = int(round(upem * 1.6))

        for gn in font.getGlyphOrder():
            old_adv, _tsb = vm.get(gn, (upem, 0))
            has_ink, _ym = headers.get(gn, (False, None))
            if has_ink and old_adv <= 0:
                zero_cnt += 1
            elif gn in fw and (old_adv < lo_fw or old_adv > hi_fw):
                mismatch_fw += 1
            elif old_adv > hi_outlier:
                outlier_cnt += 1

        total_bad = zero_cnt + mismatch_fw + outlier_cnt
        need = total_bad > 5
        parts = []
        if zero_cnt:
            parts.append(f"{zero_cnt} 个为 0")
        if mismatch_fw:
            parts.append(f"{mismatch_fw} 个全角步进偏离 {upem}u")
        if outlier_cnt:
            parts.append(f"{outlier_cnt} 个超大极值")
        summary = (
            f"检测到 {total_bad} 个字形竖排步进异常（{'、'.join(parts)}）"
            if total_bad > 0
            else f"全角字形竖排步进已统一为 {upem}u"
        )
        return Finding(need_fix=need, already_exists=not need, count=total_bad, summary=summary)

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        tmap = self._target_adv_map(font, cfg, ctx)
        tables = {"vmtx"} | ({"vhea"} if "vhea" in font else set())
        vhea_fields = {"numberOfVMetrics"} if "vhea" in font else set()
        return Footprint(
            tables=tables,
            vhea_fields=vhea_fields,
            allowed_vmtx_adv_glyphs=set(tmap.keys()),
        )

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if "vmtx" not in font:
            return
        upem = int(font["head"].unitsPerEm)
        vm = font["vmtx"].metrics
        tmap = self._target_adv_map(font, cfg, ctx)
        for gn, new_adv in tmap.items():
            _old_adv, old_tsb = vm.get(gn, (upem, 0))
            vm[gn] = (int(new_adv), int(old_tsb))
        ctx.item_notes[self.id] = {"changed": len(tmap), "mode": cfg.get("mode", "fullwidth_to_upem")}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 原有竖排步进 advanceHeight 与原字体一致 ✓"
        cnt = ctx.item_notes.get(self.id, {}).get("changed", 0)
        return f"vmtx：已统一校正 {cnt} 个字形的竖排步进 advanceHeight" if cnt else "竖排步进已整齐，未发生改动 ✓"


class VmTsbItem(RepairItem):
    id = "vm.tsb"
    group = "竖排度量"
    title = "统一竖排上边距（tsb）"
    what = "按选定基准线计算竖排顶距 tsb，使竖排时字形按同一水平参考线对齐"
    why = "原字体若有 tsb=0 或上下边距不统一，竖排会出现字形上下跳动、偏高或重叠"
    risk = "中"
    sample_text = "竖排一二三「大小高低！」"
    defaults = {
        "standard": {"enabled": False, "scope": "abnormal", "baseline_mode": "hhea_mid"},
        "handwriting": {"enabled": False, "scope": "abnormal", "baseline_mode": "ink_center"},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        if "vmtx" not in font:
            return Finding(False, False, 0, "暂无 vmtx 表（需先补建竖排度量表）")
        vm = font["vmtx"].metrics
        headers = _fast_scan_glyf_headers(font)
        zero_cnt = 0
        total_ink = 0
        for gn in font.getGlyphOrder():
            has_ink, _ = headers.get(gn, (False, None))
            if has_ink:
                total_ink += 1
                if vm.get(gn, (0, 0))[1] == 0:
                    zero_cnt += 1
        need = zero_cnt > max(5, int(total_ink * 0.05))
        return Finding(
            need_fix=need,
            already_exists=True,
            count=zero_cnt,
            summary=f"含墨迹字形 {total_ink} 个，其中 {zero_cnt} 个 tsb 为 0",
        )

    def _get_headers(self, font: TTFont, ctx: RepairContext) -> dict[str, tuple[bool, float | None]]:
        cached = ctx.font_cache.get("glyf_headers")
        if cached is not None:
            return cached
        headers = _fast_scan_glyf_headers(font)
        ctx.font_cache["glyf_headers"] = headers
        return headers

    def _target_glyphs(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> set[str]:
        if "vmtx" not in font:
            return set()
        scope = cfg.get("scope", "abnormal")
        upem = float(font["head"].unitsPerEm)
        tol = ctx.tolerance_1000 * (upem / 1000.0)
        vm = font["vmtx"].metrics
        headers = self._get_headers(font, ctx)
        out: set[str] = set()
        for gn in font.getGlyphOrder():
            has_ink, ym = headers.get(gn, (False, None))
            if not has_ink:
                continue
            if scope == "all":
                out.add(gn)
            else:
                if ym is None:
                    continue
                old_tsb = vm.get(gn, (int(upem), 0))[1]
                new_tsb = int(round(ctx.vert_origin_y - ym))
                if old_tsb == 0 or abs(new_tsb - old_tsb) > tol:
                    out.add(gn)
        return out

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        scope = cfg.get("scope", "abnormal")
        upem = int(font["head"].unitsPerEm)
        vm = font["vmtx"].metrics if "vmtx" in font else {}
        targets = self._target_glyphs(font, cfg, ctx)
        adv_fix_glyphs = {gn for gn in targets if vm.get(gn, (upem, 0))[0] <= 0}
        tables = {"vmtx"} | ({"vhea"} if "vhea" in font else set())
        vhea_fields = {"numberOfVMetrics"} if "vhea" in font else set()
        if scope == "all":
            return Footprint(
                tables=tables,
                vhea_fields=vhea_fields,
                allow_all_vmtx_tsb=True,
                allowed_vmtx_adv_glyphs=adv_fix_glyphs,
            )
        return Footprint(
            tables=tables,
            vhea_fields=vhea_fields,
            allowed_vmtx_tsb_glyphs=targets,
            allowed_vmtx_adv_glyphs=adv_fix_glyphs,
        )

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if "vmtx" not in font:
            return
        upem = int(font["head"].unitsPerEm)
        vm = font["vmtx"].metrics
        headers = self._get_headers(font, ctx)
        targets = self._target_glyphs(font, cfg, ctx)
        changed = 0
        for gn in targets:
            old_adv, old_tsb = vm.get(gn, (upem, 0))
            adv = old_adv if old_adv > 0 else upem
            _has_ink, ym = headers.get(gn, (False, None))
            if ym is not None:
                new_tsb = int(round(ctx.vert_origin_y - ym))
                if new_tsb != old_tsb:
                    changed += 1
                vm[gn] = (int(adv), new_tsb)
        ctx.item_notes[self.id] = {"changed": changed, "scope": cfg.get("scope", "abnormal")}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 原有字形 tsb 与原字体一致 ✓"
        cnt = len(diff.get("changed_tsb", []))
        mode = "全部字形" if cfg.get("scope", "abnormal") == "all" else "仅异常字形"
        return f"vmtx：已按「{mode}」重算 {cnt} 个原字形的 tsb"


class VmBlankAdvItem(RepairItem):
    id = "vm.blank_adv"
    group = "竖排度量"
    title = "修正空白字符步进"
    what = "修复 .notdef、全角空格、半角空格竖排步进为 0 的塌缩问题"
    why = "空白字符竖排步进为 0 时会导致竖排文本整段文字挤在一起重叠"
    risk = "低"
    sample_text = "前　中 后"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def _targets(self, font: TTFont) -> list[tuple[str, int]]:
        upem = int(font["head"].unitsPerEm)
        cmap = font.getBestCmap() or {}
        targets: list[tuple[str, int]] = []
        order_set = set(font.getGlyphOrder())
        if ".notdef" in order_set:
            targets.append((".notdef", upem))
        if 0x3000 in cmap:
            targets.append((cmap[0x3000], upem))
        if 0x0020 in cmap:
            sg = cmap[0x0020]
            h_aw = font["hmtx"].metrics.get(sg, (upem // 2, 0))[0]
            targets.append((sg, max(int(h_aw), upem // 3)))
        return targets

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        if "vmtx" not in font:
            return Finding(False, False, 0, "暂无 vmtx 表")
        vm = font["vmtx"].metrics
        bad = [gn for gn, _ in self._targets(font) if gn in vm and vm[gn][0] <= 0]
        return Finding(
            need_fix=len(bad) > 0,
            already_exists=True,
            count=len(bad),
            summary=f"发现 {len(bad)} 个空白字符竖排步进 <= 0" if bad else "空白字符竖排步进正常",
            affected_chars=bad,
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        gs = {gn for gn, _ in self._targets(font)}
        tables = {"vmtx"} | ({"vhea"} if "vhea" in font else set())
        vhea_fields = {"numberOfVMetrics"} if "vhea" in font else set()
        return Footprint(
            tables=tables,
            vhea_fields=vhea_fields,
            allowed_vmtx_adv_glyphs=gs,
            allowed_vmtx_tsb_glyphs=gs,
        )

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if "vmtx" not in font:
            return
        vm = font["vmtx"].metrics
        fixed: list[str] = []
        for gn, target_adv in self._targets(font):
            if gn in vm and vm[gn][0] <= 0:
                vm[gn] = (int(target_adv), 0)
                fixed.append(gn)
        ctx.item_notes[self.id] = {"fixed": fixed}

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · 空白字符步进与原字体一致 ✓"
        fixed = ctx.item_notes.get(self.id, {}).get("fixed", [])
        if fixed:
            return f"vmtx：已恢复 {len(fixed)} 个空白字符的竖排步进（{', '.join(fixed)}）"
        return "空白字符步进原本正常，未发生改动 ✓"


class VmLinegapItem(RepairItem):
    id = "vm.linegap"
    group = "竖排度量"
    title = "横排行距归零"
    what = "将 hhea.lineGap 与 OS/2.sTypoLineGap 设为 0"
    why = "部分字体自带很大 lineGap，会让 Photoshop 自动行距偏松；注意会改变横排默认行距"
    risk = "中"
    sample_text = "第一行，测试默认行距。"
    defaults = {
        "standard": {"enabled": False, "target": 0},
        "handwriting": {"enabled": False, "target": 0},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        hg = int(font["hhea"].lineGap)
        og = int(font["OS/2"].sTypoLineGap) if "OS/2" in font else 0
        need = (hg != 0) or (og != 0)
        return Finding(
            need_fix=need,
            already_exists=True,
            count=1 if need else 0,
            summary=f"当前 hhea.lineGap={hg}, OS/2.sTypoLineGap={og}",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        return Footprint(
            tables={"hhea", "OS/2"},
            hhea_fields={"lineGap"},
            os2_fields={"sTypoLineGap"},
        )

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        target = max(0, int(cfg.get("target", 0)))
        font["hhea"].lineGap = target
        if "OS/2" in font:
            font["OS/2"].sTypoLineGap = target

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · lineGap 与原字体一致 ✓"
        changed = []
        if "lineGap" in diff.get("changed_hhea_fields", []):
            changed.append("hhea.lineGap")
        if "sTypoLineGap" in diff.get("changed_os2_fields", []):
            changed.append("OS/2.sTypoLineGap")
        if changed:
            return f"已将 {', '.join(changed)} 设为 {cfg.get('target', 0)}"
        return "lineGap 原本已为目标值，未发生改动 ✓"


class VmRecalcItem(RepairItem):
    id = "vm.recalc"
    group = "竖排度量"
    title = "同步 vhea 统计值"
    what = "根据更新后的 vmtx 重算 vhea 的最大步进与最小边距统计字段"
    why = "修改 vmtx 后同步 vhea 统计信息，只在开启任意竖排度量项时才需要运行"
    risk = "低"
    stage = "post_ot"
    sample_text = "「你好，世界。」"
    defaults = {
        "standard": {"enabled": False},
        "handwriting": {"enabled": False},
    }

    def detect(self, font: TTFont, ruler: dict[str, Any]) -> Finding:
        return Finding(
            need_fix=False,
            already_exists="vhea" in font,
            count=0,
            summary="仅在修改了 vmtx 竖排度量后同步 vhea 极值统计",
        )

    def footprint(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> Footprint:
        return Footprint(
            tables={"vhea"},
            vhea_fields={
                "advanceHeightMax",
                "minTopSideBearing",
                "minBottomSideBearing",
                "yMaxExtent",
                "numberOfVMetrics",
            },
        )

    def apply(self, font: TTFont, cfg: dict[str, Any], ctx: RepairContext) -> None:
        if "vhea" not in font or "vmtx" not in font:
            return
        vh = font["vhea"]
        vm = font["vmtx"].metrics
        upem = int(font["head"].unitsPerEm)
        max_adv = 0
        min_tsb = None
        min_bsb = None
        max_ext = None
        for gn in font.getGlyphOrder():
            adv, tsb = vm.get(gn, (upem, 0))
            if adv > max_adv:
                max_adv = adv
            b = get_glyph_bounds(font, gn)
            if b is not None:
                gh = int(round(b[3] - b[1]))
                bsb = adv - (tsb + gh)
                ext = tsb + gh
                min_tsb = tsb if min_tsb is None else min(min_tsb, tsb)
                min_bsb = bsb if min_bsb is None else min(min_bsb, bsb)
                max_ext = ext if max_ext is None else max(max_ext, ext)
        vh.advanceHeightMax = max(1, max_adv)
        vh.minTopSideBearing = int(min_tsb or 0)
        vh.minBottomSideBearing = int(min_bsb or 0)
        vh.yMaxExtent = int(max_ext or max_adv)
        vh.numberOfVMetrics = len(font.getGlyphOrder())

    def explain(self, cfg: dict[str, Any], diff: dict[str, Any], ctx: RepairContext) -> str:
        if not cfg.get("enabled", False):
            return "已关闭 · vhea 统计字段与原字体一致 ✓"
        flds = [
            f for f in diff.get("changed_vhea_fields", [])
            if f in ("advanceHeightMax", "minTopSideBearing", "minBottomSideBearing", "yMaxExtent")
        ]
        if flds:
            return f"vhea：已同步统计字段（{', '.join(flds)}）"
        return "vhea 统计字段未变化 ✓"
