from __future__ import annotations

import ast
import io
import os
import unittest
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.misc.psCharStrings import T2WidthExtractor
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

import pathops

from nekotype.shared.sfnt_check import verify_sfnt_checksum
from nekotype.stitch.demo_font import get_demo_font_bytes
from nekotype.stitch.project import StitchProject as FontProject
from nekotype.stitch.verify import verify_untouched


def _build_rich_synthetic_ttf(post_format: float = 2.0) -> bytes:
    """构造带 vmtx/vhea、hdmx、LTSH、IVS(fmt14)、日文 name 1041 与 post 2.0/3.0 的测试 TTF。"""
    base_bytes = get_demo_font_bytes()
    font = TTFont(io.BytesIO(base_bytes), recalcTimestamp=False, recalcBBoxes=False)

    # 补充一个非等宽来源字以测试 hmtx/vmtx 继承
    hmtx = font["hmtx"].metrics
    vmtx = font["vmtx"].metrics
    cmap = font.getBestCmap() or {}
    donor_gn = cmap[ord("妈")]
    hmtx[donor_gn] = (960, hmtx[donor_gn][1])
    vmtx[donor_gn] = (980, 125)

    # 添加 IVS format 14
    sub14 = CmapSubtable.newSubtable(14)
    sub14.platformID = 0
    sub14.platEncID = 5
    sub14.language = 0
    sub14.cmap = {}
    sub14.uvsDict = {0xE0100: [(0x5417, None)]}
    font["cmap"].tables.append(sub14)

    # 添加 hdmx 与 LTSH
    hdmx = newTable("hdmx")
    hdmx.hdmx = {16: {gn: (15 if gn == donor_gn else 16) for gn in font.getGlyphOrder()}}
    font["hdmx"] = hdmx

    ltsh = newTable("LTSH")
    ltsh.yPels = {gn: (12 if gn == donor_gn else 1) for gn in font.getGlyphOrder()}
    font["LTSH"] = ltsh

    # 添加日文 1041 name 记录
    font["name"].setName("テストフォント", 1, 3, 1, 0x0411)
    font["name"].setName("Regular", 2, 3, 1, 0x0411)

    # 设置 post 格式
    if post_format == 3.0:
        font["post"].formatType = 3.0
        font["post"].extraNames = []
        font["post"].mapping = {}
    else:
        font["post"].formatType = 2.0

    # 添加一个假的空表验证未修改（如 gasp）
    gasp = newTable("gasp")
    gasp.version = 1
    gasp.gaspRange = {0xFFFF: 0x000F}
    font["gasp"] = gasp

    buf = io.BytesIO()
    font.save(buf)
    return buf.getvalue()


class TestNekoTypeCore(unittest.TestCase):
    def test_no_uharfbuzz_in_runtime_package(self) -> None:
        """规范要求将 uharfbuzz 移出运行时依赖，仅保留为测试/验收依赖。"""
        root = Path(__file__).resolve().parent.parent / "nekotype"
        for py in root.rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                    self.assertNotIn("uharfbuzz", names, f"{py} 不应导入 uharfbuzz")
                elif isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, "uharfbuzz", f"{py} 不应导入 uharfbuzz")

    def test_daily_export_preserves_everything_and_inherits_metrics(self) -> None:
        orig_bytes = _build_rich_synthetic_ttf(post_format=2.0)
        proj = FontProject()
        proj.load_font_bytes(orig_bytes, "rich.ttf")

        res = proj.stitch_candidates("姐")
        self.assertTrue(res["supported"])
        self.assertGreater(len(res["candidates"]), 0)
        self.assertLessEqual(len(res["candidates"]), 16)

        # 指定以「妈」为来源 A，验证继承 hmtx=960, vmtx=(980, tsb公式), hdmx=15, LTSH=12
        proj.confirm_stitch("姐", {
            "op": "⿰",
            "donor_a": "妈",
            "donor_b": "且",
            "whole_b": True,
            "scale_a": 1.0,
            "offset_a": 0.0,
            "scale_b": 1.0,
            "offset_b": 0.0,
        })

        out_bytes, fname, stats = proj.export_ttf_bytes(rename_enabled=False)
        self.assertTrue(fname.endswith("_拼字.ttf"))
        self.assertTrue(stats["verify"]["ok"], stats["verify"]["errors"])
        self.assertTrue(verify_sfnt_checksum(out_bytes)[0])

        orig_f = TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
        new_f = TTFont(io.BytesIO(out_bytes), recalcTimestamp=False, recalcBBoxes=False)

        # 验证度量继承与实测 lsb / tsb
        new_cmap = new_f.getBestCmap() or {}
        self.assertIn(ord("姐"), new_cmap)
        new_gn = new_cmap[ord("姐")]
        self.assertEqual(new_gn, new_f.getGlyphOrder()[-1])

        gs = new_f.getGlyphSet()
        bp = BoundsPen(gs)
        gs[new_gn].draw(bp)
        self.assertIsNotNone(bp.bounds)
        x0, _y0, _x1, y1 = bp.bounds

        aw, lsb = new_f["hmtx"].metrics[new_gn]
        self.assertEqual(aw, 960)
        self.assertEqual(lsb, round(x0))

        donor_gn = orig_f.getBestCmap()[ord("妈")]
        donor_bp = BoundsPen(orig_f.getGlyphSet())
        orig_f.getGlyphSet()[donor_gn].draw(donor_bp)
        donor_ymax = donor_bp.bounds[3]
        donor_ah, donor_tsb = orig_f["vmtx"].metrics[donor_gn]
        ah, tsb = new_f["vmtx"].metrics[new_gn]
        self.assertEqual(ah, donor_ah)
        self.assertEqual(tsb, round(donor_tsb + (donor_ymax - y1)))

        # 确认 hdmx 与 LTSH 已补齐且继承来源 A
        self.assertEqual(new_f["hdmx"].hdmx[16][new_gn], 15)
        self.assertEqual(new_f["LTSH"].yPels[new_gn], 12)

        # 确认新字形坐标全部为整数且 AreaPen < 0
        g = new_f["glyf"][new_gn]
        for x, y in g.coordinates:
            self.assertIsInstance(x, int)
            self.assertIsInstance(y, int)
        apen = AreaPen(gs)
        gs[new_gn].draw(apen)
        self.assertLess(apen.value, 0)

    def test_post_30_preserved(self) -> None:
        orig_bytes = _build_rich_synthetic_ttf(post_format=3.0)
        proj = FontProject()
        proj.load_font_bytes(orig_bytes, "rich30.ttf")
        proj.confirm_stitch("姐", {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True})
        out_bytes, _fn, stats = proj.export_ttf_bytes(rename_enabled=False)
        self.assertTrue(stats["verify"]["ok"])
        new_f = TTFont(io.BytesIO(out_bytes))
        self.assertEqual(float(new_f["post"].formatType), 3.0)

    def test_rename_switch_and_rules(self) -> None:
        orig_bytes = _build_rich_synthetic_ttf()
        proj = FontProject()
        proj.load_font_bytes(orig_bytes, "rich.ttf")
        proj.confirm_stitch("姐", {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True})

        out_bytes, _fn, stats = proj.export_ttf_bytes(rename_enabled=True, bump_mode="minor", include_credit=False)
        self.assertTrue(stats["verify"]["ok"])
        new_f = TTFont(io.BytesIO(out_bytes))
        name_tbl = new_f["name"]

        # 1. 删除日文记录 1041
        self.assertEqual([r for r in name_tbl.names if r.langID == 0x0411], [])

        # 2. Windows 3/1/1033 与 Mac 1/0/0 存在
        for nid in (1, 2, 3, 4, 5, 6):
            self.assertIsNotNone(name_tbl.getName(nid, 3, 1, 0x0409))
            self.assertIsNotNone(name_tbl.getName(nid, 1, 0, 0))

        # 3. PS 名纯 ASCII 且 <= 29
        ps = name_tbl.getName(6, 3, 1, 0x0409).toUnicode()
        self.assertRegex(ps, r"^[A-Za-z0-9-]+$")
        self.assertLessEqual(len(ps), 29)

        # 4. 标准 Regular 不写 ID 16/17
        self.assertIsNone(name_tbl.getName(16, 3, 1, 0x0409))
        self.assertIsNone(name_tbl.getName(17, 3, 1, 0x0409))

        # 5. 版本号四处同步 (+0.001 -> 1.001)
        self.assertAlmostEqual(float(new_f["head"].fontRevision), 1.001, places=3)
        self.assertIn("1.001", name_tbl.getName(5, 3, 1, 0x0409).toUnicode())
        self.assertIn("1.001", name_tbl.getName(3, 3, 1, 0x0409).toUnicode())
        self.assertIn("1.001", name_tbl.getName(5, 1, 0, 0).toUnicode())

        # 6. 默认不写 ID 10 署名
        self.assertIsNone(name_tbl.getName(10, 3, 1, 0x0409))

    def test_existing_glyph_protection_and_allow_replace(self) -> None:
        orig_bytes = _build_rich_synthetic_ttf()
        proj = FontProject()
        proj.load_font_bytes(orig_bytes, "rich.ttf")
        # 「好」在示例字体中已存在：默认不得覆盖
        proj.confirm_stitch("好", {"op": "⿰", "donor_a": "妈", "donor_b": "字"})
        out1, _fn1, st1 = proj.export_ttf_bytes(rename_enabled=False)
        self.assertEqual(st1["applied"], 0)
        self.assertEqual(st1["skipped"], ["好"])
        self.assertTrue(st1["verify"]["ok"])

        # 显式允许替换：必须新建末尾字形，仅修改该码位 cmap 指向，原字形索引/轮廓不变
        proj.confirm_stitch("好", {"op": "⿰", "donor_a": "妈", "donor_b": "字", "allow_replace": True})
        out2, _fn2, st2 = proj.export_ttf_bytes(rename_enabled=False)
        self.assertEqual(st2["applied"], 1)
        self.assertTrue(st2["verify"]["ok"])
        orig_f = TTFont(io.BytesIO(orig_bytes))
        new_f = TTFont(io.BytesIO(out2))
        self.assertNotEqual(orig_f.getBestCmap()[ord("好")], new_f.getBestCmap()[ord("好")])

    def test_verify_untouched_catches_tampering(self) -> None:
        orig_bytes = _build_rich_synthetic_ttf()
        f = TTFont(io.BytesIO(orig_bytes), recalcTimestamp=False, recalcBBoxes=False)
        f["vhea"].ascent += 10  # 人为篡改 vhea
        buf = io.BytesIO()
        f.save(buf)
        res = verify_untouched(orig_bytes, buf.getvalue(), rename_enabled=False)
        self.assertFalse(res["ok"])
        self.assertTrue(any("vhea" in e for e in res["errors"]))

    def test_demo_undo_redo_and_batch(self) -> None:
        proj = FontProject()
        proj.load_demo_font()
        missing = proj.scan_text("姐妹森萌")
        self.assertEqual(len(missing), 4)
        proj.confirm_stitch("姐", {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True})
        self.assertEqual(len(proj.recipe["stitches"]), 1)
        proj.undo()
        self.assertEqual(len(proj.recipe["stitches"]), 0)
        proj.redo()
        self.assertEqual(len(proj.recipe["stitches"]), 1)

    def test_existing_glyph_candidate_and_ref_overlay(self) -> None:
        proj = FontProject()
        proj.load_demo_font()

        # 已有字「好」：无论能否自动拆，都应返回 existing_glyph 供候选区置顶展示
        res_existing = proj.stitch_candidates("好")
        self.assertTrue(res_existing["exists_in_font"])
        self.assertIsNotNone(res_existing["existing_glyph"])
        self.assertEqual(res_existing["existing_glyph"]["char"], "好")
        self.assertTrue(res_existing["existing_glyph"]["svg_d"])

        # 已有字「我」（非左右/上下结构）也必须返回 existing_glyph
        res_nonbin = proj.stitch_candidates("我")
        self.assertTrue(res_nonbin["exists_in_font"])
        self.assertIsNotNone(res_nonbin["existing_glyph"])
        self.assertTrue(res_nonbin["existing_glyph"]["svg_d"])

        # 精调预览支持任意已有参考字叠影（ref_char），以及缺失参考字提示
        prev_with_ref = proj.stitch_preview(
            {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True},
            target_char="姐",
            ref_char="好",
        )
        self.assertTrue(prev_with_ref["ok"])
        self.assertTrue(prev_with_ref["ref_glyph"]["exists"])
        self.assertTrue(prev_with_ref["ref_glyph"]["svg_d"])

        prev_missing_ref = proj.stitch_preview(
            {},
            target_char="好",
            ref_char="龘",
        )
        self.assertTrue(prev_missing_ref["ok"])
        self.assertFalse(prev_missing_ref["ref_glyph"]["exists"])
        self.assertTrue(prev_missing_ref["existing_svg"])

    def test_export_cache_dirty_tracking_and_desktop_bridge(self) -> None:
        import tempfile
        import types
        from nekotype.repair.project import RepairProject
        from nekotype.shell.desktop import DesktopBridge

        proj = FontProject()
        proj.load_demo_font()
        self.assertFalse(proj.has_unsaved_changes())

        proj.confirm_stitch("姐", {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True})
        self.assertTrue(proj.has_unsaved_changes())

        # 导出预览与内存构建不应提前清除 unsaved 状态
        prev = proj.get_export_preview(rename_enabled=False)
        self.assertTrue(prev["verify"]["ok"])
        self.assertTrue(proj.has_unsaved_changes())

        b1, _f1, _s1 = proj.export_ttf_bytes(rename_enabled=False)
        self.assertTrue(proj.has_unsaved_changes())
        # 缓存命中应返回相同字节
        b2, _f2, _s2 = proj.export_ttf_bytes(rename_enabled=False)
        self.assertEqual(b1, b2)

        # 用 mock pywebview 测试 DesktopBridge.save_ttf 落盘校验与 mark_exported
        with tempfile.TemporaryDirectory() as tmp:
            out_ttf = Path(tmp) / "exported_test.ttf"
            fake_wv = types.SimpleNamespace(OPEN_DIALOG=10, SAVE_DIALOG=30)
            bridge = DesktopBridge(proj, RepairProject(), fake_wv)
            bridge.window = types.SimpleNamespace(
                create_file_dialog=lambda *_args, **_kw: str(out_ttf)
            )
            res = bridge.save_ttf({"rename_enabled": False})
            self.assertTrue(res["ok"])
            self.assertTrue(out_ttf.is_file())
            self.assertEqual(out_ttf.stat().st_size, len(b1))
            self.assertFalse(proj.has_unsaved_changes())
            self.assertEqual(proj.get_state_summary()["last_exported_path"], str(out_ttf))

    def test_otf_native_stitch_and_rename(self) -> None:
        ttf = TTFont(io.BytesIO(get_demo_font_bytes()))
        order = ttf.getGlyphOrder()
        cmap = ttf.getBestCmap() or {}
        gs = ttf.getGlyphSet()
        nom = 500
        charstrings = {}
        for gn in order:
            p = pathops.Path()
            gs[gn].draw(p.getPen())
            p = pathops.simplify(p, clockwise=False, fix_winding=True) if len(p) > 0 else p
            aw = ttf["hmtx"].metrics[gn][0]
            pen = T2CharStringPen(aw - nom, None)
            if len(p) > 0:
                p.draw(pen)
            charstrings[gn] = pen.getCharString()

        donor_gn = cmap[ord("妈")]
        p_d = pathops.Path()
        gs[donor_gn].draw(p_d.getPen())
        p_d = pathops.simplify(p_d, clockwise=False, fix_winding=True)
        pen_d = T2CharStringPen(960 - nom, None)
        p_d.draw(pen_d)
        charstrings[donor_gn] = pen_d.getCharString()

        fb = FontBuilder(1000, isTTF=False)
        fb.setupGlyphOrder(order)
        fb.setupCharacterMap(cmap)
        fb.setupCFF("DemoOTF-Regular", {"FullName": "Demo OTF Regular"}, charstrings, {"nominalWidthX": nom, "defaultWidthX": 0})
        hmtx_map = {gn: ttf["hmtx"].metrics[gn] for gn in order}
        hmtx_map[donor_gn] = (960, hmtx_map[donor_gn][1])

        fb.setupHorizontalMetrics(hmtx_map)
        fb.setupHorizontalHeader(ascent=880, descent=-120)
        fb.setupVerticalMetrics({gn: ttf["vmtx"].metrics[gn] for gn in order})
        fb.setupVerticalHeader()
        fb.setupNameTable({"familyName": "Demo OTF", "styleName": "Regular"})
        fb.setupOS2()
        fb.setupPost()
        fb.setupHead(fontRevision=1.0, created=3800000000, modified=3800000000)

        # 添加 VORG 表与日文 1041 name 记录
        vorg = newTable("VORG")
        vorg.majorVersion = 1
        vorg.minorVersion = 0
        vorg.defaultVertOriginY = 880
        vorg.VOriginRecords = {donor_gn: 865}
        fb.font["VORG"] = vorg
        fb.font["name"].setName("デモOTF", 1, 3, 1, 0x0411)

        buf = io.BytesIO()
        fb.font.save(buf)
        orig_otf_bytes = buf.getvalue()

        proj = FontProject()
        st = proj.load_font_bytes(orig_otf_bytes, "DemoOTF.otf")
        self.assertEqual(st["basic"]["font_format"], "otf")
        self.assertEqual(proj.font_format, "otf")

        proj.confirm_stitch("姐", {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True})

        # 日常导出（保持 .otf 后缀，不改名）
        out_daily, fname_daily, stats_daily = proj.export_ttf_bytes(rename_enabled=False)
        self.assertTrue(fname_daily.endswith(".otf"))
        self.assertTrue(out_daily.startswith(b"OTTO"))
        self.assertTrue(stats_daily["verify"]["ok"], stats_daily["verify"]["errors"])
        self.assertEqual(stats_daily["verify"]["summary"]["font_format"], "otf")

        new_f = TTFont(io.BytesIO(out_daily), recalcTimestamp=False, recalcBBoxes=False)
        new_gn = new_f.getBestCmap()[ord("姐")]
        self.assertEqual(new_f["hmtx"].metrics[new_gn][0], 960)
        self.assertEqual(new_f["VORG"].VOriginRecords[new_gn], 865)

        # 发版改名导出（同步更新 cff.fontNames 与 name 表，清理 1041）
        out_rel, fname_rel, stats_rel = proj.export_ttf_bytes(rename_enabled=True, bump_mode="minor")
        self.assertTrue(fname_rel.endswith(".otf"))
        self.assertTrue(stats_rel["verify"]["ok"], stats_rel["verify"]["errors"])
        rel_f = TTFont(io.BytesIO(out_rel), recalcTimestamp=False, recalcBBoxes=False)
        self.assertEqual(
            rel_f["CFF "].cff.fontNames[0],
            stats_rel["export_names"]["ps_name"],
        )
        self.assertEqual([r for r in rel_f["name"].names if r.langID == 0x0411], [])


if __name__ == "__main__":
    unittest.main()
