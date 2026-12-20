import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wechat_multi_app", ROOT / "app.py")
APP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(APP)


class SmokeTests(unittest.TestCase):
    def test_nine_default_avatars_are_present(self):
        self.assertEqual(len(list((ROOT / "assets" / "icons").rglob("*.png"))), 9)

    def test_status_reports_supported_platform_key(self):
        status = APP.detect_status()
        self.assertIn(status["platform_key"], {"macos", "windows", "unsupported"})
        self.assertIn("ready", status)

    def test_display_name_validation(self):
        self.assertTrue(APP.valid_display_name("微信工作"))
        self.assertFalse(APP.valid_display_name("../WeChat"))
        self.assertFalse(APP.valid_display_name(""))
        self.assertFalse(APP.valid_display_name("x" * 41))

    def test_mac_source_is_never_a_clone(self):
        if APP.platform.system().lower() == "darwin":
            source = APP.mac_find_wechat()
            if source:
                with (source / "Contents" / "Info.plist").open("rb") as f:
                    import plistlib
                    self.assertEqual(plistlib.load(f).get("CFBundleIdentifier"), APP.BASE_BUNDLE)

    def test_numbered_wechat_clones_are_recognized_regardless_of_installer(self):
        self.assertFalse(APP.is_numbered_wechat_clone("com.tencent.xinWeChat"))
        self.assertTrue(APP.is_numbered_wechat_clone("com.tencent.xinWeChat2"))
        self.assertTrue(APP.is_numbered_wechat_clone("com.tencent.xinWeChat3"))
        self.assertFalse(APP.is_numbered_wechat_clone("com.example.other"))


if __name__ == "__main__":
    unittest.main()
