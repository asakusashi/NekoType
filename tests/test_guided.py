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
