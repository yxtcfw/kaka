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

    def test_brand_icon_config_and_assets(self):
        config = (ROOT / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn('brandIcon = "/kaka-mark.svg"', config)
        self.assertTrue((ROOT / "static" / "kaka-mark.svg").is_file())
        self.assertTrue((ROOT / "static" / "favicon.svg").is_file())

    def test_head_template_declares_favicon(self):
        head = (ROOT / "layouts" / "partials" / "head.html").read_text(encoding="utf-8")
        self.assertIn('rel="icon" href="{{ "/favicon.svg" | relURL }}" type="image/svg+xml"', head)

    def test_brand_mark_prefers_icon_with_fallback(self):
        baseof = (ROOT / "layouts" / "baseof.html").read_text(encoding="utf-8")
        self.assertIn('class="brand-mark{{ if .Site.Params.brandIcon }} has-icon{{ end }}"', baseof)
        self.assertIn('{{ with .Site.Params.brandIcon }}<img src="{{ . | relURL }}" alt="">', baseof)
        self.assertIn('{{ else }}{{ substr .Site.Title 0 1 }}{{ end }}', baseof)
        css = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn(".brand-mark.has-icon { background: transparent; }", css)
        self.assertIn(".brand-mark img { display: block; width: 100%; height: 100%; }", css)


if __name__ == "__main__":
    unittest.main()
