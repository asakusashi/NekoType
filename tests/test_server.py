from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from nekotype.shell.server import create_server
from nekotype.stitch.project import StitchProject as FontProject


class TestNekoTypeServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.project = FontProject()
        cls.server = create_server(cls.project, host="127.0.0.1", port=0)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _req(self, method: str, path: str, body: dict | None = None, raw: bytes | None = None, headers: dict | None = None) -> tuple[int, bytes]:
        data = raw
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base_url + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def test_nine_endpoints_flow(self) -> None:
        # 1. 静态首页
        code, html = self._req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("野猫字台", html.decode("utf-8"))
        self.assertIn("拼字台", html.decode("utf-8"))
        self.assertIn("修字台", html.decode("utf-8"))

        # 2. 拒绝无效/损坏字体数据
        code, payload = self._req("POST", "/api/stitch/font/open", raw=b"BADDATA", headers={"X-Filename": "bad.ttf"})
        self.assertEqual(code, 400)
        self.assertIn("无法识别", json.loads(payload)["error"])

        # 3. 载入示例字体
        code, payload = self._req("POST", "/api/stitch/font/open", body={"demo": True})
        self.assertEqual(code, 200)
        st = json.loads(payload)
        self.assertTrue(st["loaded"])

        # 4. 扫描台词缺字
        code, payload = self._req("POST", "/api/stitch/scan", body={"text": "姐妹"})
        self.assertEqual(code, 200)
        missing = json.loads(payload)["missing"]
        self.assertEqual([m["char"] for m in missing], ["姐", "妹"])

        # 5. 生成候选
        code, payload = self._req("POST", "/api/stitch/candidates", body={"char": "姐", "ids_override": "⿰妈且"})
        self.assertEqual(code, 200)
        cands = json.loads(payload)["candidates"]
        self.assertGreater(len(cands), 0)

        # 6. 预览（含参考叠影 ref_char）& 已有字候选 & 轮廓
        code, payload = self._req("POST", "/api/stitch/candidates", body={"char": "好"})
        self.assertEqual(code, 200)
        ex_res = json.loads(payload)
        self.assertTrue(ex_res["exists_in_font"])
        self.assertTrue(ex_res["existing_glyph"]["svg_d"])

        code, payload = self._req("POST", "/api/stitch/preview", body={
            "char": "姐",
            "spec": {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True},
            "ref_char": "好",
        })
        self.assertEqual(code, 200)
        prev = json.loads(payload)
        self.assertTrue(prev["ok"])
        self.assertTrue(prev["ref_glyph"]["exists"])
        self.assertTrue(prev["ref_glyph"]["svg_d"])
        self.assertGreater(len(prev["contrast_chars"]), 0)

        code, payload = self._req("POST", "/api/stitch/contours", body={"char": "妈", "op": "⿰"})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(payload)["ok"])

        # 7. 确认与撤销/重做
        code, payload = self._req("POST", "/api/stitch/confirm", body={
            "char": "姐",
            "spec": {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True},
        })
        self.assertEqual(code, 200)
        self.assertIn("姐", json.loads(payload)["recipe"]["stitches"])

        code, payload = self._req("POST", "/api/stitch/undo", body={"action": "undo"})
        self.assertEqual(code, 200)
        self.assertNotIn("姐", json.loads(payload)["recipe"]["stitches"])

        code, payload = self._req("POST", "/api/stitch/undo", body={"action": "redo"})
        self.assertEqual(code, 200)
        self.assertIn("姐", json.loads(payload)["recipe"]["stitches"])

        # 8. 导出自检预览（不清除 dirty）+ 下载 TTF（清除 dirty）+ 下载记录
        code, payload = self._req("POST", "/api/stitch/export", body={"action": "preview", "rename_enabled": True})
        self.assertEqual(code, 200)
        exp_prev = json.loads(payload)
        self.assertTrue(exp_prev["verify"]["ok"])

        code, st_payload = self._req("GET", "/api/stitch/state")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(st_payload)["dirty"])

        code, ttf_bytes = self._req("GET", "/api/stitch/export?kind=ttf&rename=0")
        self.assertEqual(code, 200)
        self.assertTrue(ttf_bytes.startswith(b"\x00\x01\x00\x00"))

        code, st_payload2 = self._req("GET", "/api/stitch/state")
        self.assertEqual(code, 200)
        st2 = json.loads(st_payload2)
        self.assertFalse(st2["dirty"])
        self.assertTrue(st2["last_exported_path"])

        code, rec_bytes = self._req("GET", "/api/stitch/export?kind=recipe")
        self.assertEqual(code, 200)
        self.assertIn("stitches", json.loads(rec_bytes))

    def test_otf_upload_and_export_flow(self) -> None:
        import io
        import pathops
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.t2CharStringPen import T2CharStringPen
        from fontTools.ttLib import TTFont
        from nekotype.stitch.demo_font import get_demo_font_bytes

        ttf = TTFont(io.BytesIO(get_demo_font_bytes()))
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
        fb.setupCFF("SrvOTF-Reg", {"FullName": "Srv OTF"}, charstrings, {"nominalWidthX": 0, "defaultWidthX": 0})
        fb.setupHorizontalMetrics({gn: ttf["hmtx"].metrics[gn] for gn in order})
        fb.setupHorizontalHeader(ascent=880, descent=-120)
        fb.setupNameTable({"familyName": "Srv OTF", "styleName": "Regular"})
        fb.setupOS2()
        fb.setupPost()
        fb.setupHead(fontRevision=1.0, created=3800000000, modified=3800000000)
        buf = io.BytesIO()
        fb.font.save(buf)

        code, payload = self._req("POST", "/api/stitch/font/open", raw=buf.getvalue(), headers={"X-Filename": "Srv.otf"})
        self.assertEqual(code, 200)
        st = json.loads(payload)
        self.assertEqual(st["basic"]["font_format"], "otf")

        code, _ = self._req("POST", "/api/stitch/confirm", body={
            "char": "姐",
            "spec": {"op": "⿰", "donor_a": "妈", "donor_b": "且", "whole_b": True},
        })
        self.assertEqual(code, 200)

        code, otf_bytes = self._req("GET", "/api/stitch/export?kind=ttf&rename=0")
        self.assertEqual(code, 200)
        self.assertTrue(otf_bytes.startswith(b"OTTO"))


if __name__ == "__main__":
    unittest.main()
