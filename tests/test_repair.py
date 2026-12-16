from __future__ import annotations

import copy
import io
import json
import threading
import unittest
import urllib.error
import urllib.request

import pathops
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from nekotype.repair.base import Footprint, RepairContext, RepairItem
from nekotype.repair.ot_merge import (
    ALL_TARGET_SCRIPTS,
    apply_gsub_incremental,
    read_ligature_map,
    read_single_subst_map,
)
from nekotype.repair.project import RepairProject
from nekotype.repair.ruler import load_default_ruler
from nekotype.repair.style_detect import compute_vert_origin_y
from nekotype.repair.verify import verify_repair_footprint
from nekotype.shared.glyph_ops import add_cmap_mapping
from nekotype.shell.server import create_server
from nekotype.stitch.demo_font import get_demo_font_bytes
from nekotype.stitch.project import StitchProject


def _draw_rect_tt(x0: float, y0: float, x1: float, y1: float) -> pathops.Path:
    p = pathops.Path()
    pen = p.getPen()
    pen.moveTo((x0, y0))
    pen.lineTo((x1, y0))
    pen.lineTo((x1, y1))
    pen.lineTo((x0, y1))
    pen.closePath()
    return pathops.simplify(p, clockwise=True, fix_winding=True)


def _build_repair_test_ttf(
    *,
    with_vmtx: bool = True,
    with_existing_gsub: bool = False,
    with_ja_name: bool = True,
    post_format: float = 2.0,
) -> bytes:
    """构造含丰富中文+日文+标点+空白字形的测试 TTF（支持 post 2.0 / 3.0）。"""
    base_bytes = get_demo_font_bytes()
    font = TTFont(io.BytesIO(base_bytes), recalcTimestamp=False, recalcBBoxes=False)
    upem = int(font["head"].unitsPerEm)
    glyf = font["glyf"]
    hmtx = font["hmtx"].metrics
    vmtx = font["vmtx"].metrics if "vmtx" in font else {}

    extra_glyphs: dict[int, tuple[str, pathops.Path, int]] = {
        ord("。"): ("period_cjk", _draw_rect_tt(120, 60, 260, 200), upem),
        ord("、"): ("comma_cjk", _draw_rect_tt(140, 80, 260, 200), upem),
        ord("，"): ("comma_full", _draw_rect_tt(140, 60, 260, 260), upem),
        ord("「"): ("corner_open", _draw_rect_tt(520, 420, 760, 820), upem),
        ord("」"): ("corner_close", _draw_rect_tt(220, -40, 460, 360), upem),
        ord("（"): ("paren_open", _draw_rect_tt(560, 40, 720, 760), upem),
        ord("）"): ("paren_close", _draw_rect_tt(280, 40, 440, 760), upem),
        ord("！"): ("exclam_full", _draw_rect_tt(440, 120, 560, 780), upem),
        ord("？"): ("question_full", _draw_rect_tt(320, 120, 680, 780), upem),
        ord("〜"): ("wave_301c", _draw_rect_tt(100, 320, 900, 440), upem),
        ord("～"): ("wave_ff5e", _draw_rect_tt(100, 320, 900, 440), upem),
        ord("—"): ("emdash", _draw_rect_tt(60, 350, 940, 430), upem),
        ord("…"): ("ellipsis", _build_3dots_path(), upem),
        ord("："): ("colon_full", _draw_rect_tt(440, 180, 560, 620), upem),
        ord("；"): ("semi_full", _draw_rect_tt(440, 140, 560, 620), upem),
        ord("“"): ("quote_open", _draw_rect_tt(260, 520, 460, 760), upem),
        ord("”"): ("quote_close", _draw_rect_tt(540, 520, 740, 760), upem),
        ord("〝"): ("dprime_open", _draw_rect_tt(180, 540, 420, 800), upem),
        ord("〟"): ("dprime_close", _draw_rect_tt(580, -20, 820, 240), upem),
        ord("っ"): ("small_tsu", _draw_rect_tt(260, 140, 620, 460), upem),
        0x3000: ("ideospace", pathops.Path(), upem),
        0x0020: ("space", pathops.Path(), upem // 2),
    }

    order = list(font.getGlyphOrder())
    for cp, (gname, p, aw) in extra_glyphs.items():
        if cp in (font.getBestCmap() or {}):
            continue
        pen = TTGlyphPen(None)
        if len(p) > 0:
            p.draw(pen)
        g = pen.glyph(dropImpliedOnCurves=True)
        order.append(gname)
        font.setGlyphOrder(order)
        glyf[gname] = g
        g.recalcBounds(glyf)
        lsb = int(round(g.xMin)) if g.numberOfContours > 0 else 0
        hmtx[gname] = (aw, lsb)
        if "vmtx" in font:
            # 刻意让部分标点/空白带缺陷供检测（全角空格 0，部分标点 tsb 偏大）
            vadv = 0 if cp in (0x3000, 0x0020) else upem
            tsb = 20 if cp == ord("！") else 80
            vmtx[gname] = (vadv, tsb)
        add_cmap_mapping(font, cp, gname)

    font["maxp"].numGlyphs = len(order)
    if with_ja_name:
        font["name"].setName("テストフォント", 1, 3, 1, 0x0411)

    if with_existing_gsub:
        # 预置一条原字体已有的 vert 规则（如 っ -> .existing_vert）
        vgn = "small_tsu.orig_vert"
        p = _draw_rect_tt(320, 180, 660, 500)
        pen = TTGlyphPen(None)
        p.draw(pen)
        order.append(vgn)
        font.setGlyphOrder(order)
        glyf[vgn] = pen.glyph(dropImpliedOnCurves=True)
        glyf[vgn].recalcBounds(glyf)
        hmtx[vgn] = (upem, int(round(glyf[vgn].xMin)))
        if "vmtx" in font:
            vmtx[vgn] = (upem, 100)
        font["maxp"].numGlyphs = len(order)
        apply_gsub_incremental(font, vert_map={"small_tsu": vgn})

    if not with_vmtx:
        if "vmtx" in font:
            del font["vmtx"]
        if "vhea" in font:
            del font["vhea"]

    if post_format == 3.0:
        font["post"].formatType = 3.0
        font["post"].extraNames = []
        font["post"].mapping = {}

    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def _build_3dots_path() -> pathops.Path:
    parts = [
        _draw_rect_tt(120, 340, 220, 440),
        _draw_rect_tt(450, 340, 550, 440),
        _draw_rect_tt(780, 340, 880, 440),
    ]
    merged = pathops.Path()
    for part in parts:
        part.draw(merged.getPen())
    return merged


class TestRepairStudio(unittest.TestCase):
    def test_default_off_zero_diff_guarantee(self) -> None:
        """打开字体默认全关闭，构建与导出必须和原字体逐字节一致。"""
        orig = _build_repair_test_ttf(with_vmtx=True)
        proj = RepairProject()
        st = proj.load_font_bytes(orig, "sample.ttf")

        self.assertTrue(st["loaded"])
        self.assertFalse(st["any_enabled"])
        self.assertFalse(st["has_unsaved_changes"])
        for it in st["items"]:
            self.assertFalse(it["config"]["enabled"], f"{it['id']} 默认必须关闭")

        exported, fname, report = proj.export_font_bytes()
        self.assertEqual(exported, orig)
        self.assertEqual(fname, "sample.ttf")
        self.assertTrue(report["verify"]["passed"])
        self.assertEqual(report["tables"]["added"], [])
        self.assertEqual(report["tables"]["changed"], [])

    def test_profile_switch_never_resets_user_toggles(self) -> None:
        """切换标准/手写仅更新未手改的推荐参数，绝不重置用户已勾选的开关。"""
        orig = _build_repair_test_ttf()
        proj = RepairProject()
        proj.load_font_bytes(orig, "sample.ttf")

        res = proj.set_item("vm.tsb", {"enabled": True})
        self.assertTrue(res["ok"])
        res2 = proj.set_item("gp.vpal", {"enabled": True, "strength": 0.42})
        self.assertTrue(res2["ok"])

        st = proj.set_profile("handwriting")
        cfg_map = {it["id"]: it["config"] for it in st["items"]}
        self.assertTrue(cfg_map["vm.tsb"]["enabled"])
        self.assertTrue(cfg_map["gp.vpal"]["enabled"])
        # 用户手改过的 strength 保留为 0.42，而 vm.tsb 的推荐模式切为 ink_center
        self.assertAlmostEqual(cfg_map["gp.vpal"]["strength"], 0.42, places=2)
        self.assertEqual(cfg_map["vm.tsb"]["baseline_mode"], "ink_center")

    def test_dependency_prompt_and_cascade(self) -> None:
        """lg.slant_lig 依赖 lg.slant 与 lg.exclaim；关依赖时级联关闭。"""
        orig = _build_repair_test_ttf()
        proj = RepairProject()
        proj.load_font_bytes(orig, "sample.ttf")

        res = proj.set_item("lg.slant_lig", {"enabled": True}, auto_enable_deps=False)
        self.assertFalse(res["ok"])
        self.assertTrue(res["needs_deps"])
        self.assertEqual(set(res["missing_deps"]), {"lg.slant", "lg.exclaim"})

        res_ok = proj.set_item("lg.slant_lig", {"enabled": True}, auto_enable_deps=True)
        self.assertTrue(res_ok["ok"])
        cfg_map = {it["id"]: it["config"] for it in res_ok["state"]["items"]}
        self.assertTrue(cfg_map["lg.slant"]["enabled"])
        self.assertTrue(cfg_map["lg.exclaim"]["enabled"])
        self.assertTrue(cfg_map["lg.slant_lig"]["enabled"])

        # 关闭 lg.slant 应自动级联关闭 lg.slant_lig 并返回 auto_disabled 清单（U3）
        res_off = proj.set_item("lg.slant", {"enabled": False})
        cfg_map2 = {it["id"]: it["config"] for it in res_off["state"]["items"]}
        self.assertFalse(cfg_map2["lg.slant_lig"]["enabled"])
        self.assertTrue(any(d["id"] == "lg.slant_lig" for d in res_off["auto_disabled"]))

    def test_all_non_destructive_and_destructive_items_with_verify(self) -> None:
        """逐组验证修字项实际生效并严格通过动态 Footprint 核验。"""
        orig = _build_repair_test_ttf(with_vmtx=True, with_ja_name=True)
        proj = RepairProject()
        proj.load_font_bytes(orig, "sample.ttf")

        # 一键开启安全推荐设置 + 额外开启高风险/扩展项全跑通
        proj.apply_recommended()
        for extra_id in ("vm.vhea_sign", "vm.linegap", "vm.recalc", "pu.h_pos", "pu.colon", "lg.dash", "lg.ellipsis", "lg.slant", "lg.slant_lig", "nm.rename", "nm.drop_ja"):
            proj.set_item(extra_id, {"enabled": True}, auto_enable_deps=True)

        exported, fname, report = proj.export_font_bytes()
        self.assertTrue(report["verify"]["passed"], msg=str(report["verify"]["errors"]))
        self.assertTrue(fname.endswith("_整修.ttf"))
        self.assertGreater(report["counts"]["added_glyphs"], 5)

        out_font = TTFont(io.BytesIO(exported))
        # 验证日语 0x0411 名称已删
        self.assertFalse(any(r.langID == 0x0411 for r in out_font["name"].names))
        # 验证 GSUB 与 GPOS 均已构建并覆盖全部 6 个脚本
        gsub_scripts = {sr.ScriptTag for sr in out_font["GSUB"].table.ScriptList.ScriptRecord}
        self.assertTrue(set(ALL_TARGET_SCRIPTS).issubset(gsub_scripts))
        gpos_scripts = {sr.ScriptTag for sr in out_font["GPOS"].table.ScriptList.ScriptRecord}
        self.assertTrue(set(ALL_TARGET_SCRIPTS).issubset(gpos_scripts))

        # 验证空白字符步进修复
        cmap = out_font.getBestCmap() or {}
        self.assertGreater(out_font["vmtx"].metrics[cmap[0x3000]][0], 0)
        self.assertGreater(out_font["vmtx"].metrics[cmap[0x0020]][0], 0)

        # 验证预览接口（竖排 + 横排 + 4 个预设）
        prev_v = proj.preview_text("？！波浪〜〜——……", direction="vertical")
        self.assertGreater(len(prev_v["before"]["items"]), 0)
        self.assertGreater(len(prev_v["after"]["items"]), 0)
        # 修整后连字数量应减少 item 数（波浪/破折号/省略号/叹号合并）
        self.assertLess(len(prev_v["after"]["items"]), len(prev_v["before"]["items"]))

        prev_h = proj.preview_text("「你好，世界。」", direction="horizontal")
        self.assertEqual(prev_h["before"]["direction"], "horizontal")
        self.assertEqual(prev_h["after"]["direction"], "horizontal")

    def test_create_vmtx_on_horizontal_only_font(self) -> None:
        """无 vmtx 的横排字体开启 vm.create 后可干净新建 vmtx + vhea 且核验通过。"""
        orig = _build_repair_test_ttf(with_vmtx=False)
        proj = RepairProject()
        proj.load_font_bytes(orig, "no_vmtx.ttf")
        proj.set_item("vm.create", {"enabled": True})
        exported, _fname, report = proj.export_font_bytes()
        self.assertTrue(report["verify"]["passed"], msg=str(report["verify"]["errors"]))
        self.assertEqual(sorted(report["tables"]["added"]), ["vhea", "vmtx"])

    def test_ot_merge_lookup_order_and_existing_preserved(self) -> None:
        """验证 GSUB Lookup 严格 6 步顺序（①vert -> ②wave -> ③兜底vert -> ④salt+ss01 -> ⑤dlig）且不删旧规则。"""
        orig = _build_repair_test_ttf(with_vmtx=True, with_existing_gsub=True)
        proj = RepairProject()
        proj.load_font_bytes(orig, "with_gsub.ttf")
        for item_id in ("pu.v_gen", "lg.wave", "lg.slant", "lg.exclaim", "lg.slant_lig"):
            proj.set_item(item_id, {"enabled": True}, auto_enable_deps=True)

        exported, _fname, report = proj.export_font_bytes()
        self.assertTrue(report["verify"]["passed"], msg=str(report["verify"]["errors"]))
        out_font = TTFont(io.BytesIO(exported))

        # 既有规则 small_tsu -> small_tsu.orig_vert 必须依然保留
        vert_map = read_single_subst_map(out_font, "vert")
        self.assertEqual(vert_map.get("small_tsu"), "small_tsu.orig_vert")

        # FeatureList 必须按标签字母排序
        tags = [fr.FeatureTag for fr in out_font["GSUB"].table.FeatureList.FeatureRecord]
        self.assertEqual(tags, sorted(tags))

        # 验证 liga(wave) < fallback_vert 索引，以及 salt/ss01 < ！？ dlig 索引
        feat_lookups: dict[str, list[int]] = {}
        for fr in out_font["GSUB"].table.FeatureList.FeatureRecord:
            feat_lookups.setdefault(fr.FeatureTag, []).extend(fr.Feature.LookupListIndex)

        wave_liga_idx = max(feat_lookups["liga"])
        fallback_vert_idx = max(feat_lookups["vert"])
        slant_idx = max(feat_lookups["ss01"])
        dlig_idx = max(feat_lookups["dlig"])
        self.assertLess(wave_liga_idx, fallback_vert_idx)
        self.assertLess(slant_idx, dlig_idx)

        # 若测试环境含 uharfbuzz，直接用真实 HarfBuzz 整形验证竖排波形 & 斜叹号连字
        try:
            import uharfbuzz as hb
        except ImportError:
            return
        hb_face = hb.Face(exported)
        hb_font = hb.Font(hb_face)

        buf_wave = hb.Buffer()
        buf_wave.add_str("〜〜")
        buf_wave.direction = "ttb"
        buf_wave.guess_segment_properties()
        hb.shape(hb_font, buf_wave, {"vert": True, "liga": True, "dlig": True})
        self.assertEqual(len(buf_wave.glyph_infos), 1)
        gname_wave = out_font.getGlyphName(buf_wave.glyph_infos[0].codepoint)
        self.assertIn("wave.vert", gname_wave)

        buf_ex = hb.Buffer()
        buf_ex.add_str("！？")
        buf_ex.guess_segment_properties()
        hb.shape(hb_font, buf_ex, {"salt": True, "dlig": True})
        self.assertEqual(len(buf_ex.glyph_infos), 1)
        gname_slig = out_font.getGlyphName(buf_ex.glyph_infos[0].codepoint)
        self.assertIn("slig", gname_slig)

    def test_verify_rejects_undeclared_changes(self) -> None:
        """如果某个修改项谎报 Footprint（例如越界改 cmap），核验器必须拦截导出。"""
        orig = _build_repair_test_ttf()
        font = TTFont(io.BytesIO(orig))
        cmap = font.getBestCmap() or {}
        target_g = cmap[ord("。")]
        add_cmap_mapping(font, 0x9F99, target_g)  # 未在 Footprint 声明修改 cmap
        buf = io.BytesIO()
        font.save(buf)

        class LyingItem(RepairItem):
            id = "fake.lying"
            def detect(self, font, ruler):
                raise NotImplementedError
            def footprint(self, font, cfg, ctx):
                return Footprint(tables=set())
            def apply(self, font, cfg, ctx):
                pass

        y_top, y_info = compute_vert_origin_y(font, baseline_mode="hhea_mid")
        ctx = RepairContext("standard", y_top, y_info, load_default_ruler(), 20)
        res = verify_repair_footprint(orig, buf.getvalue(), [LyingItem()], {"fake.lying": {"enabled": True}}, font, ctx)
        self.assertFalse(res["passed"])
        self.assertTrue(any("cmap" in e for e in res["errors"]))

    def test_otf_repair_and_export(self) -> None:
        """OTF (CFF) 字体进行连字/替代集/GPOS/命名修复后，轮廓方向与 T2 宽度校验均通过。"""
        ttf = TTFont(io.BytesIO(_build_repair_test_ttf()))
        order = ttf.getGlyphOrder()
        cmap = ttf.getBestCmap() or {}
        gs = ttf.getGlyphSet()
        charstrings = {}
        for gn in order:
            p = pathops.Path()
            gs[gn].draw(p.getPen())
            p = pathops.simplify(p, clockwise=False, fix_winding=True) if len(p) > 0 else p
            pen = T2CharStringPen(ttf["hmtx"].metrics[gn][0], None)
            if len(p) > 0:
                p.draw(pen)
            charstrings[gn] = pen.getCharString()

        fb = FontBuilder(1000, isTTF=False)
        fb.setupGlyphOrder(order)
        fb.setupCharacterMap(cmap)
        fb.setupCFF("RepairOTF-Reg", {"FullName": "Repair OTF"}, charstrings, {"nominalWidthX": 0, "defaultWidthX": 0})
        fb.setupHorizontalMetrics({gn: ttf["hmtx"].metrics[gn] for gn in order})
        fb.setupVerticalMetrics({gn: ttf["vmtx"].metrics[gn] for gn in order})
        fb.setupHorizontalHeader(ascent=880, descent=-120)
        fb.setupVerticalHeader()
        fb.setupNameTable({"familyName": "Repair OTF", "styleName": "Regular"})
        fb.setupOS2()
        fb.setupPost()
        fb.setupHead(fontRevision=1.0, created=3800000000, modified=3800000000)
        buf = io.BytesIO()
        fb.font.save(buf)

        proj = RepairProject()
        proj.load_font_bytes(buf.getvalue(), "RepairOTF.otf")
        for item_id in ("pu.v_gen", "gp.vhal", "gp.vkrn", "lg.exclaim", "lg.wave", "lg.dash", "lg.ellipsis", "lg.slant", "lg.slant_lig"):
            proj.set_item(item_id, {"enabled": True}, auto_enable_deps=True)

        exported, fname, report = proj.export_font_bytes()
        self.assertTrue(fname.endswith(".otf"))
        self.assertTrue(exported.startswith(b"OTTO"))
        self.assertTrue(report["verify"]["passed"], msg=str(report["verify"]["errors"]))

    def test_shell_isolation_between_stitch_and_repair(self) -> None:
        """通过 HTTP API 验证拼字台与修字台彻底隔离：打开和改动互不影响。"""
        stitch = StitchProject()
        repair = RepairProject()
        server = create_server(stitch, repair, host="127.0.0.1", port=0)
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        def req(method: str, path: str, body: dict | None = None):
            raw = json.dumps(body).encode("utf-8") if body is not None else None
            hdrs = {"Content-Type": "application/json"} if body is not None else {}
            r = urllib.request.Request(base_url + path, data=raw, headers=hdrs, method=method)
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        try:
            # 仅在修字台打开字体并开启项，拼字台仍为未打开状态
            c, st_r = req("POST", "/api/repair/font/open", {"demo": True})
            self.assertEqual(c, 200)
            self.assertTrue(st_r["loaded"])

            c, st_s = req("GET", "/api/stitch/state")
            self.assertEqual(c, 200)
            self.assertFalse(st_s["loaded"])

            # 在修字台启用项
            c, item_r = req("POST", "/api/repair/item", {"item_id": "vm.tsb", "patch": {"enabled": True}})
            self.assertEqual(c, 200)
            self.assertTrue(item_r["has_unsaved_changes"])

            # 顶层 shell/state 只看到 repair_unsaved = True
            c, sh = req("GET", "/api/shell/state")
            self.assertEqual(c, 200)
            self.assertTrue(sh["repair_unsaved"])
            self.assertFalse(sh["stitch_unsaved"])
        finally:
            server.shutdown()
            server.server_close()

    def test_quit_confirm_message_checks_opened_and_unsaved(self) -> None:
        """彻底退出前：未打开字体无提示；仅打开字体有提示；有未导出修改明确提示未导出项。"""
        from nekotype.shell.desktop import build_quit_confirm_message

        stitch = StitchProject()
        repair = RepairProject()
        self.assertIsNone(build_quit_confirm_message(stitch, repair))

        # 仅在修字台打开字体（全项默认关闭，无修改）也应在彻底退出前提示已打开字体
        repair.load_demo_font()
        msg_open = build_quit_confirm_message(stitch, repair)
        self.assertIsNotNone(msg_open)
        self.assertIn("尚未保存或导出", msg_open or "")

        # 修字台启用项之后，提示未导出修复项
        repair.set_item("vm.tsb", {"enabled": True})
        msg_rep = build_quit_confirm_message(stitch, repair)
        self.assertIsNotNone(msg_rep)
        self.assertIn("修字台", msg_rep or "")
        self.assertIn("尚未导出", msg_rep or "")

        # 拼字台确认拼字之后，同时汇总双台未导出信息
        stitch.load_demo_font()
        stitch.confirm_stitch("姐", {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True})
        msg_both = build_quit_confirm_message(stitch, repair)
        self.assertIsNotNone(msg_both)
        self.assertIn("拼字台", msg_both or "")
        self.assertIn("修字台", msg_both or "")

    def test_post_30_add_glyphs_and_o6_no_restore(self) -> None:
        """B1 + O2 + O6: post 3.0 字体开启新增字形项不报 KeyError，且关闭表还原开关后仍通过真实核验。"""
        orig = _build_repair_test_ttf(with_vmtx=True, post_format=3.0)
        proj = RepairProject(background_verify_delay=0.0)
        proj.restore_undeclared_tables = False
        proj.load_font_bytes(orig, "post30.ttf")
        for iid in ("pu.v_gen", "pu.kana", "lg.exclaim", "lg.wave", "vm.tsb"):
            proj.set_item(iid, {"enabled": True}, auto_enable_deps=True)
        exported, _fname, report = proj.export_font_bytes()
        self.assertTrue(report["verify"]["passed"], msg=str(report["verify"]["errors"]))
        self.assertGreater(report["counts"]["added_glyphs"], 0)
        self.assertTrue(any("（" in x for x in report["added_glyph_names"]))

    def test_undo_redo_solo_preview_and_recommended_plan(self) -> None:
        """U4/U6/U10/U11 + P2/P3: 撤销重做、只看这一项、风格参数反馈、推荐清单及后台异步核验。"""
        import time

        orig = _build_repair_test_ttf(with_vmtx=True)
        proj = RepairProject(background_verify_delay=0.05)
        proj.load_font_bytes(orig, "ux.ttf")

        plan = proj.get_recommended_plan()
        self.assertGreater(len(plan), 0)
        st_rec = proj.apply_recommended(selected_ids=[plan[0]["id"]])
        self.assertTrue(st_rec["can_undo"])
        self.assertEqual(
            sum(1 for it in st_rec["items"] if it["config"]["enabled"]),
            1,
        )

        # 等待后台异步完整核验跑完
        for _ in range(40):
            if proj.get_state()["verify_status"] == "passed":
                break
            time.sleep(0.03)
        self.assertEqual(proj.get_state()["verify_status"], "passed")

        # 撤销与重做
        st_u = proj.undo()
        self.assertFalse(st_u["any_enabled"])
        self.assertTrue(st_u["can_redo"])
        st_r = proj.redo()
        self.assertTrue(st_r["any_enabled"])

        # 风格切换返回 changed_params
        st_prof = proj.set_profile("handwriting")
        self.assertGreater(len(st_prof.get("changed_params", [])), 0)

        # 高亮与只看这一项预览
        prev = proj.preview_text(
            "「你好！」",
            direction="vertical",
            highlight_item_id="lg.exclaim",
            solo_item_id="lg.exclaim",
        )
        self.assertTrue(any(it["highlighted"] for it in prev["after"]["items"]))

    def test_drop_aat_tables_and_footprint(self) -> None:
        """建议 1：ot.drop_aat 检测并安全清理互斥 Apple AAT 表（mort / morx），通过 Footprint 核验。"""
        from fontTools.ttLib.tables.DefaultTable import DefaultTable

        orig_base = _build_repair_test_ttf(with_vmtx=True)
        font = TTFont(io.BytesIO(orig_base), recalcTimestamp=False, recalcBBoxes=False)
        for tag in ("mort", "morx"):
            t = DefaultTable(tag)
            t.data = b"\x00\x01\x00\x00\x00\x00\x00\x00"
            font[tag] = t
        buf = io.BytesIO()
        font.save(buf)
        orig_with_aat = buf.getvalue()

        proj = RepairProject(background_verify_delay=0.0)
        st = proj.load_font_bytes(orig_with_aat, "aat.ttf")
        item_map = {it["id"]: it for it in st["items"]}
        self.assertTrue(item_map["ot.drop_aat"]["finding"]["need_fix"])
        self.assertEqual(item_map["ot.drop_aat"]["finding"]["count"], 2)

        # 未开启时不删原表
        exported0, _f0, rep0 = proj.export_font_bytes()
        self.assertEqual(exported0, orig_with_aat)
        self.assertTrue(rep0["verify"]["passed"])

        # 开启后干净移除 mort 与 morx 并通过核验
        proj.set_item("ot.drop_aat", {"enabled": True})
        exported1, _f1, rep1 = proj.export_font_bytes()
        self.assertTrue(rep1["verify"]["passed"], msg=str(rep1["verify"]["errors"]))
        self.assertEqual(sorted(rep1["tables"]["removed"]), ["mort", "morx"])
        out_font = TTFont(io.BytesIO(exported1))
        self.assertNotIn("mort", out_font)
        self.assertNotIn("morx", out_font)

    def test_ligatures_inherit_existing_vert_vrt2(self) -> None:
        """建议 2：仅开连字项时，自动读取原字体已有 vert / vrt2 映射并生成竖排连字版本。"""
        orig_base = _build_repair_test_ttf(with_vmtx=True, with_existing_gsub=False)
        font = TTFont(io.BytesIO(orig_base), recalcTimestamp=False, recalcBBoxes=False)
        upem = int(font["head"].unitsPerEm)
        cmap = font.getBestCmap() or {}
        wave_g = cmap[ord("〜")]
        dash_g = cmap[ord("—")]
        ex_g = cmap[ord("！")]
        glyf = font["glyf"]
        hmtx = font["hmtx"].metrics
        vmtx = font["vmtx"].metrics
        order = list(font.getGlyphOrder())

        vert_fixtures = {
            wave_g: (f"{wave_g}.orig_vert", _draw_rect_tt(440, 100, 560, 760)),
            dash_g: (f"{dash_g}.orig_vrt2", _draw_rect_tt(460, 40, 540, 820)),
            ex_g: (f"{ex_g}.orig_vert", _draw_rect_tt(440, 120, 560, 780)),
        }
        for _base, (vg, path) in vert_fixtures.items():
            pen = TTGlyphPen(None)
            path.draw(pen)
            order.append(vg)
            font.setGlyphOrder(order)
            glyf[vg] = pen.glyph(dropImpliedOnCurves=True)
            glyf[vg].recalcBounds(glyf)
            hmtx[vg] = (upem, int(round(glyf[vg].xMin)))
            vmtx[vg] = (upem, 80)
        font["maxp"].numGlyphs = len(order)

        # wave/exclam 放在 vert，emdash 故意只放在 vrt2
        apply_gsub_incremental(
            font,
            vert_map={wave_g: f"{wave_g}.orig_vert", ex_g: f"{ex_g}.orig_vert"},
        )
        # 追加一条单独的 vrt2 映射到 dash_g.orig_vrt2
        from fontTools.otlLib.builder import SingleSubstBuilder
        from nekotype.repair.ot_merge import _append_feature_lookups_and_rebuild_scripts, _append_lookup_to_list
        sb = SingleSubstBuilder(font, None)
        sb.mapping[dash_g] = f"{dash_g}.orig_vrt2"
        lk = sb.build()
        gsub = font["GSUB"].table
        idx = _append_lookup_to_list(gsub, lk)
        _append_feature_lookups_and_rebuild_scripts(gsub, {"vrt2": [idx]})

        buf = io.BytesIO()
        font.save(buf)

        proj = RepairProject(background_verify_delay=0.0)
        proj.load_font_bytes(buf.getvalue(), "existing_vert.ttf")
        for iid in ("lg.wave", "lg.dash", "lg.exclaim"):
            proj.set_item(iid, {"enabled": True})
        exported, _fn, rep = proj.export_font_bytes()
        self.assertTrue(rep["verify"]["passed"], msg=str(rep["verify"]["errors"]))

        out_font = TTFont(io.BytesIO(exported))
        liga_map = read_ligature_map(out_font, "liga")
        dlig_map = read_ligature_map(out_font, "dlig")
        self.assertIn((f"{wave_g}.orig_vert", f"{wave_g}.orig_vert"), liga_map)
        self.assertIn((f"{dash_g}.orig_vrt2", f"{dash_g}.orig_vrt2"), liga_map)
        self.assertIn((f"{ex_g}.orig_vert", f"{ex_g}.orig_vert"), dlig_map)

    def test_ligature_also_liga_option(self) -> None:
        """建议 3：连字支持 also_liga 选项，同时确保 lookup 顺序依然严格符合规范。"""
        orig = _build_repair_test_ttf(with_vmtx=True)
        proj = RepairProject(background_verify_delay=0.0)
        proj.load_font_bytes(orig, "liga_opt.ttf")
        proj.set_item("lg.dash", {"enabled": True, "also_liga": False})
        proj.set_item("lg.exclaim", {"enabled": True, "also_liga": True})
        proj.set_item("lg.slant", {"enabled": True})
        exported, _fn, rep = proj.export_font_bytes()
        self.assertTrue(rep["verify"]["passed"], msg=str(rep["verify"]["errors"]))

        out_font = TTFont(io.BytesIO(exported))
        cmap = out_font.getBestCmap() or {}
        dash_g = cmap[ord("—")]
        ex_g = cmap[ord("！")]
        liga_map = read_ligature_map(out_font, "liga")
        dlig_map = read_ligature_map(out_font, "dlig")
        # lg.dash 关闭 also_liga：只在 dlig，不在 liga
        self.assertNotIn((dash_g, dash_g), liga_map)
        self.assertIn((dash_g, dash_g), dlig_map)
        # lg.exclaim 开启 also_liga：同时在 liga 和 dlig
        self.assertIn((ex_g, ex_g), liga_map)
        self.assertIn((ex_g, ex_g), dlig_map)

    def test_u2500_box_drawings_vertical_dash_support(self) -> None:
        """补充 U+2500（─）的竖排生成与长破折号连字支持。"""
        orig_base = _build_repair_test_ttf(with_vmtx=True)
        font = TTFont(io.BytesIO(orig_base), recalcTimestamp=False, recalcBBoxes=False)
        upem = int(font["head"].unitsPerEm)
        order = list(font.getGlyphOrder())
        p = _draw_rect_tt(0, 320, 1000, 380)
        pen = TTGlyphPen(None)
        p.draw(pen)
        order.append("box_h")
        font.setGlyphOrder(order)
        font["glyf"]["box_h"] = pen.glyph(dropImpliedOnCurves=True)
        font["glyf"]["box_h"].recalcBounds(font["glyf"])
        font["hmtx"].metrics["box_h"] = (upem, 0)
        font["vmtx"].metrics["box_h"] = (upem, 100)
        font["maxp"].numGlyphs = len(order)
        add_cmap_mapping(font, 0x2500, "box_h")
        buf = io.BytesIO()
        font.save(buf)

        proj = RepairProject(background_verify_delay=0.0)
        proj.load_font_bytes(buf.getvalue(), "u2500.ttf")
        proj.set_item("pu.v_gen", {"enabled": True})
        proj.set_item("lg.dash", {"enabled": True})
        exported, _fn, rep = proj.export_font_bytes()
        self.assertTrue(rep["verify"]["passed"], msg=str(rep["verify"]["errors"]))

        out_font = TTFont(io.BytesIO(exported))
        vmap = read_single_subst_map(out_font, "vert")
        liga = read_ligature_map(out_font, "liga")
        self.assertIn("box_h", vmap)
        self.assertIn(("box_h", "box_h"), liga)
        self.assertIn((vmap["box_h"], vmap["box_h"]), liga)

    def test_vm_tsb_with_zero_adv_and_vpal_only_verify_pass(self) -> None:
        """Bug 修复：含 adv=0 墨迹字形时，vm.tsb 与 gp.vpal 单独及组合开启均通过 Footprint 核验。"""
        orig_base = _build_repair_test_ttf(with_vmtx=True)
        font = TTFont(io.BytesIO(orig_base), recalcTimestamp=False, recalcBBoxes=False)
        cmap = font.getBestCmap() or {}
        # 故意把部分有墨迹的标点/汉字的 vmtx 设为 (0, 0)
        for ch in ("！", "？", "。"):
            gn = cmap.get(ord(ch))
            if gn:
                font["vmtx"].metrics[gn] = (0, 0)
        buf = io.BytesIO()
        font.save(buf)
        bad_bytes = buf.getvalue()

        for combo in (["vm.tsb"], ["gp.vpal"], ["vm.vhea_sign", "vm.blank_adv", "vm.tsb", "gp.vpal"]):
            proj = RepairProject(background_verify_delay=0.0)
            proj.load_font_bytes(bad_bytes, "mixed_zero.ttf")
            for iid in combo:
                proj.set_item(iid, {"enabled": True, "strength": 0.25} if iid == "gp.vpal" else {"enabled": True})
            _exp, _fn, rep = proj.export_font_bytes()
            self.assertTrue(rep["verify"]["passed"], msg=f"combo={combo} errors={rep['verify']['errors']}")

    def test_vm_vadv_normalizes_mixed_vertical_advances(self) -> None:
        """vm.vadv：统一全角汉字与标点混乱的竖排步进（0 / 1200 / 359 -> 1000），且正常字体不误触发推荐。"""
        orig_base = _build_repair_test_ttf(with_vmtx=True)
        font = TTFont(io.BytesIO(orig_base), recalcTimestamp=False, recalcBBoxes=False)
        upem = int(font["head"].unitsPerEm)
        cmap = font.getBestCmap() or {}
        han_chars = [chr(cp) for cp in cmap if 0x4E00 <= cp <= 0x9FFF]
        self.assertGreaterEqual(len(han_chars), 2)
        for idx, ch in enumerate(han_chars[:10]):
            gn = cmap[ord(ch)]
            font["vmtx"].metrics[gn] = (0 if idx % 2 == 0 else int(upem * 1.2), 100)
        font["vmtx"].metrics[cmap[ord("：")]] = (359, 0)
        font["vmtx"].metrics[cmap[ord("！")]] = (733, 0)
        buf = io.BytesIO()
        font.save(buf)

        proj = RepairProject(background_verify_delay=0.0)
        st = proj.load_font_bytes(buf.getvalue(), "mixed_vadv.ttf")
        it_map = {it["id"]: it for it in st["items"]}
        self.assertTrue(it_map["vm.vadv"]["finding"]["need_fix"])
        plan_ids = {p["id"] for p in proj.get_recommended_plan()}
        self.assertIn("vm.vadv", plan_ids)

        proj.set_item("vm.vadv", {"enabled": True})
        proj.set_item("vm.tsb", {"enabled": True})
        exported, _fn, rep = proj.export_font_bytes()
        self.assertTrue(rep["verify"]["passed"], msg=str(rep["verify"]["errors"]))
        out_font = TTFont(io.BytesIO(exported))
        vm_out = out_font["vmtx"].metrics
        for ch in han_chars[:10]:
            self.assertEqual(vm_out[cmap[ord(ch)]][0], upem)
        self.assertEqual(vm_out[cmap[ord("：")]][0], upem)
        self.assertEqual(vm_out[cmap[ord("！")]][0], upem)

    def test_pu_vgen_centers_offcenter_upright_punct_and_quote_bottom_placement(self) -> None:
        """偏左全角正立标点（！：）竖排自动居中且不动原横排；缺 U+301F 时闭引号自动克隆移至左下。"""
        from nekotype.shared.glyph_ops import get_glyph_bounds

        orig_base = _build_repair_test_ttf(with_vmtx=True)
        font = TTFont(io.BytesIO(orig_base), recalcTimestamp=False, recalcBBoxes=False)
        upem = int(font["head"].unitsPerEm)
        cmap = font.getBestCmap() or {}
        glyf = font["glyf"]

        # 把 ！ 和 ： 移到左侧偏离中线，同时把 〟 去掉只保留顶部 〞 (0x301E)
        for ch in ("！", "："):
            gn = cmap[ord(ch)]
            p = _draw_rect_tt(160, 120, 280, 620)
            pen = TTGlyphPen(None)
            p.draw(pen)
            glyf[gn] = pen.glyph(dropImpliedOnCurves=True)
            glyf[gn].recalcBounds(glyf)
            font["hmtx"].metrics[gn] = (upem, 160)

        # 添加顶部 〞 (0x301E) 并移除 〟 (0x301F) 映射
        order = list(font.getGlyphOrder())
        p_e = _draw_rect_tt(380, 520, 600, 780)
        pen_e = TTGlyphPen(None)
        p_e.draw(pen_e)
        order.append("dprime_top")
        font.setGlyphOrder(order)
        glyf["dprime_top"] = pen_e.glyph(dropImpliedOnCurves=True)
        glyf["dprime_top"].recalcBounds(glyf)
        font["hmtx"].metrics["dprime_top"] = (upem, 380)
        font["vmtx"].metrics["dprime_top"] = (upem, 80)
        font["maxp"].numGlyphs = len(order)
        for sub in font["cmap"].tables:
            sub.cmap.pop(0x301F, None)
        add_cmap_mapping(font, 0x301E, "dprime_top")

        buf = io.BytesIO()
        font.save(buf)

        proj = RepairProject(background_verify_delay=0.0)
        proj.load_font_bytes(buf.getvalue(), "offcenter_quote.ttf")
        proj.set_item("pu.v_gen", {"enabled": True})
        proj.set_item("pu.quote", {"enabled": True})
        exported, _fn, rep = proj.export_font_bytes()
        self.assertTrue(rep["verify"]["passed"], msg=str(rep["verify"]["errors"]))

        out_font = TTFont(io.BytesIO(exported))
        out_cmap = out_font.getBestCmap() or {}
        vmap = read_single_subst_map(out_font, "vert")

        for ch in ("！", "："):
            bg = out_cmap[ord(ch)]
            self.assertIn(bg, vmap)
            ob = get_glyph_bounds(out_font, bg)
            vb = get_glyph_bounds(out_font, vmap[bg])
            self.assertIsNotNone(ob)
            self.assertIsNotNone(vb)
            # 原横排不动（仍在左侧 ~220），竖排副本居中在 ~500
            self.assertLess((ob[0] + ob[2]) / 2.0, 300.0)
            self.assertAlmostEqual((vb[0] + vb[2]) / 2.0, 0.5 * upem, delta=2.0)

        # 闭引号 ” 映射到移至左下角的新字形，开引号 “ 映射到右上角
        q_open_v = vmap[out_cmap[ord("“")]]
        q_close_v = vmap[out_cmap[ord("”")]]
        bo = get_glyph_bounds(out_font, q_open_v)
        bc = get_glyph_bounds(out_font, q_close_v)
        self.assertGreater((bo[0] + bo[2]) / 2.0, 0.6 * upem)
        self.assertGreater((bo[1] + bo[3]) / 2.0, 0.5 * upem)
        self.assertLess((bc[0] + bc[2]) / 2.0, 0.4 * upem)
        self.assertLess((bc[1] + bc[3]) / 2.0, 0.4 * upem)


if __name__ == "__main__":
    unittest.main()
