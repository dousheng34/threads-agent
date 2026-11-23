"""Unit tests for portfolio_studio (3-account handmade PC portfolio & reviews engine)."""
import tempfile
import unittest
from pathlib import Path
from PIL import Image

import portfolio_studio as ps


class TestPortfolioStudio(unittest.TestCase):
    def test_manifest_assets_exist(self):
        self.assertTrue(ps.has_portfolio_assets())
        m = ps.load_manifest()
        self.assertGreaterEqual(len(m["works"]), 20)
        self.assertGreaterEqual(len(m["reviews"]), 10)
        for acc in ("esse", "studentswork", "pedagog"):
            prefix = ps.ACCOUNT_STYLES[acc]["prefix"]
            for kind in ("imac", "mb", "paper", "plaster"):
                self.assertTrue((ps.ASSETS_DIR / "plates" / f"{prefix}_{kind}.jpg").exists())

    def test_build_portfolio_carousel_all_3_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            for acc in ("esse.slaid.kz", "studentswork.kz", "pedagog_mektebi"):
                got = ps.build_portfolio_carousel(acc, tmp, seed=123)
                self.assertEqual(len(got["ids"]), 6)
                self.assertEqual(len(got["paths"]), 6)
                self.assertTrue(got["spec"]["portfolio"])
                text = got["spec"]["post_text"]
                self.assertTrue(text and not text.endswith("."))
                for p in got["paths"]:
                    with Image.open(p) as im:
                        self.assertEqual(im.size, (1080, 1350))

    def test_rotation_avoids_recent_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = ps.build_portfolio_carousel("esse.slaid.kz", tmp, seed=1)
            second = ps.build_portfolio_carousel(
                "esse.slaid.kz",
                tmp,
                recent_works=first["used_works"],
                recent_reviews=first["used_reviews"],
                seed=2,
            )
            self.assertTrue(set(first["used_works"]).isdisjoint(set(second["used_works"])))

    def test_render_portfolio_photo_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mode in ("device", "flatlay", "reviews"):
                img_id, uw, ur = ps.render_portfolio_photo("pedagog_mektebi", tmp, mode=mode, seed=7)
                self.assertIsNotNone(img_id)
                p = Path(tmp) / f"{img_id}.png"
                self.assertTrue(p.exists())
                with Image.open(p) as im:
                    self.assertEqual(im.size, (1080, 1350))
                self.assertTrue(bool(uw) or bool(ur))


if __name__ == "__main__":
    unittest.main()
