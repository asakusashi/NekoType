import unittest
from types import SimpleNamespace
from nekotype.shell.desktop import DesktopBridge
from nekotype.repair.project import RepairProject


class Guided(unittest.TestCase):
    def setUp(self):
        self.project = RepairProject(background_verify_delay=0)
        self.project.load_demo_font()

    def test_cancel_keeps_dirty(self):
        p = self.project
        p.apply_recommended(["gp.vkrn"])
        bridge = DesktopBridge(None, p, SimpleNamespace(SAVE_DIALOG=1))
        bridge.window = SimpleNamespace(create_file_dialog=lambda *a, **k: None)
        self.assertTrue(bridge.repair_save_font()["cancelled"])
        self.assertTrue(p.has_unsaved_changes())

    def test_nested_dependencies(self):
        state = self.project.apply_recommended(["gp.vkrn"])
        self.assertEqual({i["id"] for i in state["items"] if i["config"]["enabled"]},
                         {"gp.vkrn", "gp.vhal", "pu.v_wire", "pu.v_gen"})
        self.assertTrue(self.project.export_font_bytes()[2]["verify"]["passed"])

    def test_scoped_vertical_spacing(self):
        import io
        from fontTools.ttLib import TTFont
        from tests.test_repair import _build_repair_test_ttf
        from tools.line_check import compare_line

        font = TTFont(io.BytesIO(_build_repair_test_ttf()))
        cmap = font.getBestCmap()
        chars = [chr(cp) for cp in cmap if 0x4e00 <= cp <= 0x9fff][:2]
        text = ''.join(chars)
        for ch in chars:
            font['vmtx'].metrics[cmap[ord(ch)]] = (0, 100)
        buf = io.BytesIO()
        font.save(buf)
        raw = buf.getvalue()
        p = self.project
        p.load_font_bytes(raw)
        self.assertEqual(p.preview_text(text)['abnormal'], chars)
        p.set_item('vm.vadv', dict(enabled=True, mode='only_abnormal', only_chars=chars[:1]))
        out = p.export_font_bytes()[0]
        for direction, expected in [('horizontal', []), ('vertical', chars[:1])]:
            result = p.preview_text(text, direction=direction)['check']
            self.assertEqual(result['basic'], expected)
            self.assertEqual(result, compare_line(raw, out, text, direction, {}))

    def test_ligature_is_optional(self):
        from tools.line_check import compare_line
        p = self.project
        p.set_item('lg.exclaim', dict(enabled=True, combos=['！！']))
        out = p.export_font_bytes()[0]
        result = p.preview_text('！！', direction='horizontal')['check']
        self.assertEqual(result, {'basic': [], 'selected': ['！']})
        self.assertEqual(result, compare_line(p.orig_bytes, out, '！！', 'horizontal', {'dlig': True}))

    def test_verify_interruption_restore(self):
        from unittest.mock import patch
        p = self.project
        p.set_item('lg.exclaim', dict(enabled=True, combos=['！！']))
        p.export_font_bytes()
        saved = p.export_recipe_json()
        p.set_item('lg.exclaim', dict(combos=['！？']))
        with patch('nekotype.repair.project.verify_repair_footprint', side_effect=RuntimeError):
            p._run_background_verify(p.get_state()['version'])
        self.assertEqual(p.get_state()['verify_status'], 'failed')
        p.restore_verified()
        self.assertEqual(p.export_recipe_json(), saved)
        self.assertTrue(p.export_font_bytes()[2]['verify']['passed'])

    def test_new_font_audit_fails_before_swap(self):
        from unittest.mock import patch
        from tests.test_repair import _build_repair_test_ttf
        p = self.project
        p.set_item('lg.exclaim', dict(enabled=True))
        old = p.orig_bytes, p.export_recipe_json(), p.get_state()['version']
        with patch('nekotype.repair.project.get_font_basic_info', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                p.load_font_bytes(_build_repair_test_ttf())
        self.assertEqual(old, (p.orig_bytes, p.export_recipe_json(), p.get_state()['version']))

    def test_save_during_another_edit(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        p = self.project
        p.set_item('lg.exclaim', dict(enabled=True, combos=['！！']))
        before = p.export_snapshot()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'copy.ttf'

            def choose(*args, **kwargs):
                p.set_item('lg.exclaim', dict(combos=['！？']))
                return [str(path)]

            bridge = DesktopBridge(None, p, SimpleNamespace(SAVE_DIALOG=1))
            bridge.window = SimpleNamespace(create_file_dialog=choose)
            self.assertTrue(bridge.repair_save_font()['ok'])
            self.assertEqual(path.read_bytes(), before[0])
            self.assertEqual(path.with_suffix('.nekorepair.json').read_text(encoding='utf8'), before[3])
            self.assertTrue(p.has_unsaved_changes())
            with patch('nekotype.shell.desktop.os.replace', side_effect=OSError):
                self.assertFalse(bridge.repair_save_font()['ok'])
            self.assertEqual(path.read_bytes(), before[0])
            self.assertTrue(p.has_unsaved_changes())

    def test_undo_failure_preserves_history(self):
        from unittest.mock import patch
        p = self.project
        p.set_item('lg.exclaim', dict(enabled=True, combos=['！！']))
        p.set_item('lg.exclaim', dict(combos=['！？']))
        original = p._run_fast_build_locked
        calls = [True, False]

        def build():
            if calls.pop(0):
                raise ValueError('interrupted')
            original()

        with patch.object(p, '_run_fast_build_locked', build):
            with self.assertRaises(ValueError):
                p.undo()
        self.assertEqual(p.recipe['items']['lg.exclaim']['combos'], ['！？'])
        p.undo()
        self.assertEqual(p.recipe['items']['lg.exclaim']['combos'], ['！！'])

    def test_favorites_survive_desktop_restart_without_expanding(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        p = self.project
        p.set_item('lg.exclaim', dict(enabled=True, combos=['！！']))
        p.set_item('nm.rename', dict(enabled=True))
        with TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)):
            saved = DesktopBridge(None, p, None).repair_favorites(True)
            self.assertEqual(saved, {'lg.exclaim': {'combos': ['！！']}})
            other = RepairProject(background_verify_delay=0)
            other.load_demo_font()
            other.recall_effects(DesktopBridge(None, other, None).repair_favorites())
            self.assertEqual(other.export_font_bytes()[2]['counts']['added_glyphs'], 1)
            self.assertEqual(other.recall_effects(saved)['applied_effects'], 0)
            other.undo()
            self.assertFalse(other.has_any_enabled())
