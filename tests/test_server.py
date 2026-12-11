from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from nekotype.core.project import FontProject
from nekotype.server import create_server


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
        self.assertIn("野猫拼字台", html.decode("utf-8"))

        # 2. 拒绝 OTF
        code, payload = self._req("POST", "/api/font/open", raw=b"OTTOdummy", headers={"X-Filename": "bad.otf"})
        self.assertEqual(code, 400)
        self.assertIn(".ttf", json.loads(payload)["error"])

        # 3. 载入示例字体
        code, payload = self._req("POST", "/api/font/open", body={"demo": True})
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
        code, payload = self._req("POST", "/api/export", body={"action": "preview", "rename_enabled": True})
        self.assertEqual(code, 200)
        exp_prev = json.loads(payload)
        self.assertTrue(exp_prev["verify"]["ok"])

        code, st_payload = self._req("GET", "/api/state")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(st_payload)["dirty"])

        code, ttf_bytes = self._req("GET", "/api/export?kind=ttf&rename=0")
        self.assertEqual(code, 200)
        self.assertTrue(ttf_bytes.startswith(b"\x00\x01\x00\x00"))

        code, st_payload2 = self._req("GET", "/api/state")
        self.assertEqual(code, 200)
        st2 = json.loads(st_payload2)
        self.assertFalse(st2["dirty"])
        self.assertTrue(st2["last_exported_path"])

        code, rec_bytes = self._req("GET", "/api/export?kind=recipe")
        self.assertEqual(code, 200)
        self.assertIn("stitches", json.loads(rec_bytes))


if __name__ == "__main__":
    unittest.main()
