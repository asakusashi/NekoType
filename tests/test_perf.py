from __future__ import annotations

import io
import time
import unittest

import pathops
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from nekotype.repair.project import RepairProject
from nekotype.shared.glyph_ops import add_cmap_mapping
from nekotype.shared.sfnt_check import diff_fonts
from nekotype.stitch.demo_font import get_demo_font_bytes


def _build_large_post30_ttf(total_glyphs: int = 12000) -> bytes:
    """快速构造指定字形数的大字库（含 post 3.0 与 vmtx），供 O1 性能基准与防退化测试使用。"""
    font = TTFont(io.BytesIO(get_demo_font_bytes()), recalcTimestamp=False, recalcBBoxes=False)
    upem = int(font["head"].unitsPerEm)
    glyf = font["glyf"]
    hmtx = font["hmtx"].metrics
    vmtx = font["vmtx"].metrics

    p = pathops.Path()
    pen = p.getPen()
    pen.moveTo((120, 80))
    pen.lineTo((860, 80))
    pen.lineTo((860, 760))
    pen.lineTo((120, 760))
    pen.closePath()
    tpen = TTGlyphPen(None)
    p.draw(tpen)
    sample_g = tpen.glyph(dropImpliedOnCurves=True)
    raw_data = sample_g.compile(glyf)

    # 添加测试标点
    cmap = font.getBestCmap() or {}
    if ord("。") not in cmap:
        glyf["period_cjk"] = sample_g
        hmtx["period_cjk"] = (upem, 120)
        vmtx["period_cjk"] = (upem, 0)
        font.setGlyphOrder(list(font.getGlyphOrder()) + ["period_cjk"])
        add_cmap_mapping(font, ord("。"), "period_cjk")

    order = list(font.getGlyphOrder())
    cur = len(order)
    extra_needed = max(0, total_glyphs - cur)
    from fontTools.ttLib.tables._g_l_y_f import Glyph

    for i in range(extra_needed):
        gn = f"g{cur + i:05d}"
        g = Glyph()
        g.data = raw_data
        glyf[gn] = g
        hmtx[gn] = (upem, 120)
        vmtx[gn] = (upem, 0)
        order.append(gn)

    font.setGlyphOrder(order)
    font["maxp"].numGlyphs = len(order)
    font["post"].formatType = 3.0
    font["post"].extraNames = []
    font["post"].mapping = {}

    buf = io.BytesIO()
    font.save(buf)
    return buf.getvalue()


class TestRepairPerformance(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.large_ttf = _build_large_post30_ttf(12000)

    def test_large_font_open_toggle_and_diff_budgets(self) -> None:
        """O1 性能基准：大字库打开 < 2.0s、单次开关快速档 < 0.5s、非轮廓 diff_fonts < 0.2s。"""
        proj = RepairProject(background_verify_delay=0.0)

        t0 = time.perf_counter()
        st = proj.load_font_bytes(self.large_ttf, "large_post30.ttf")
        open_sec = time.perf_counter() - t0
        self.assertTrue(st["loaded"])
        self.assertLess(open_sec, 2.0, f"大字库打开耗时过长: {open_sec:.3f}s")

        t1 = time.perf_counter()
        res = proj.set_item("vm.tsb", {"enabled": True})
        toggle_sec = time.perf_counter() - t1
        self.assertTrue(res["ok"])
        self.assertLess(toggle_sec, 0.5, f"单次开关快速档耗时过长: {toggle_sec:.3f}s")

        # 触发字节级 diff_fonts（不改轮廓的场景应在 0.2s 内）
        orig_bytes = proj.orig_bytes
        new_bytes = proj._cached_bytes
        assert orig_bytes is not None and new_bytes is not None
        t2 = time.perf_counter()
        d = diff_fonts(orig_bytes, new_bytes, orig_font=proj._orig_font)
        diff_sec = time.perf_counter() - t2
        self.assertEqual(d["modified_glyphs"], [])
        self.assertLess(diff_sec, 0.2, f"字节级 diff_fonts 耗时过长: {diff_sec:.3f}s")

        # post 3.0 下新增字形 + 导出完整核验也必须全部通过
        proj.set_item("pu.v_gen", {"enabled": True})
        exported, _fname, report = proj.export_font_bytes()
        self.assertTrue(report["verify"]["passed"], msg=str(report["verify"]["errors"]))
        self.assertGreater(len(exported), 0)


if __name__ == "__main__":
    unittest.main()
