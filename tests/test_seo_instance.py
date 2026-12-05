import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SeoInstanceTests(unittest.TestCase):
    def test_homepage_title_is_seo_friendly(self):
        home = (ROOT / "content" / "_index.md").read_text(encoding="utf-8")
        self.assertIn('title: "流量卡办理与大流量套餐对比"', home)
        self.assertNotIn('title: "首页"', home)

    def test_og_image_config_and_asset(self):
        config = (ROOT / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn('ogImage = "https://kaka.yxtcfw.cn/og-image.png"', config)
        self.assertTrue((ROOT / "static" / "og-image.png").is_file())

    def test_head_template_uses_og_image_fallback(self):
        head = (ROOT / "layouts" / "partials" / "head.html").read_text(encoding="utf-8")
        self.assertIn(".Params.image | default .Site.Params.ogImage", head)


if __name__ == "__main__":
    unittest.main()
