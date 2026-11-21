"""Tests for scout_brief.py (pure, no network, no bot import needed)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scout_brief

SAMPLE_BRIEF = """# SCOUT-БРИФ — ТОЛЫҚ НАРЫҚ ТАЛДАУЫ — 2026-11-20

## 2. Бәсекелестер — бақылау тізімі

### Диплом / курстық / антиплагиат (studentswork.kz)
- @diplom_academ.kz — 120 оқырман, диплом 180 000 ₸.
- @finally_diplom — 1 050 оқырман.

### Презентация / слайд / эссе (esse.slaid.kz)
- @anelii.y — 740 оқырман, 80 ₸/слайд.

### Мұғалімдер / ҚМЖ / аттестация (pedagog_mektebi)
- @ustaz365.kz — Instagram 82 000.

## 8. Бұрыштар — Claude-агентке (идея, дайын мәтін емес)

### studentswork.kz
1. «Антиплагиат есебін оқу: 93% деген не? ЖИ үлесі қайда?» — механика.
2. «Дипломды блокпен жинау: 1–2 күнде бір блок» — әдіс-посты.

### esse.slaid.kz
1. «Gamma vs қолмен: бір мәтін, екі слайд — комиссия нені көреді?» — хук.
2. Ескерту: 14.09.2026 Gamma-ны ұсынған пост — алып тастау керек.

### pedagog_mektebi
1. «80/90/100/110 vs 82/87/108/113 — үш кесте, бір аттестация. Сенікі қайсы?»
"""


class TestLoadScoutBrief(unittest.TestCase):
    def _write(self, text):
        fd, path = tempfile.mkstemp(suffix=".md", prefix="scout_brief_test_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_missing_file_returns_empty_dict_never_raises(self):
        self.assertEqual(scout_brief.load_scout_brief("/tmp/does-not-exist-scout-brief.md"), {})

    def test_empty_file_returns_empty_dict(self):
        self.assertEqual(scout_brief.load_scout_brief(self._write("   \n")), {})

    def test_file_without_sections_returns_empty_dict(self):
        self.assertEqual(scout_brief.load_scout_brief(self._write("# hello\nno sections here\n")), {})

    def test_sample_brief_kazakh_angles_per_account(self):
        got = scout_brief.load_scout_brief(self._write(SAMPLE_BRIEF))
        self.assertEqual(len(got["studentswork.kz"]), 2)
        self.assertIn("Антиплагиат есебін оқу", got["studentswork.kz"][0])
        self.assertEqual(len(got["esse.slaid.kz"]), 1)  # "Ескерту:" is not an angle
        self.assertNotIn("Gamma-ны ұсынған", " ".join(got["esse.slaid.kz"]))
        self.assertEqual(len(got["pedagog_mektebi"]), 1)
        self.assertEqual(len(got["trends"]), 4)  # flat, studentswork -> esse -> pedagog
        self.assertEqual(got["trends"][0], got["studentswork.kz"][0])
        self.assertEqual(got["watchlist"], ["diplom_academ.kz", "finally_diplom", "anelii.y", "ustaz365.kz"])

    def test_env_override(self):
        path = self._write(SAMPLE_BRIEF)
        os.environ["SCOUT_BRIEF_PATH"] = path
        self.addCleanup(os.environ.pop, "SCOUT_BRIEF_PATH")
        self.assertEqual(len(scout_brief.load_scout_brief()["trends"]), 4)

    def test_explicit_path_beats_env_override(self):
        os.environ["SCOUT_BRIEF_PATH"] = "/tmp/does-not-exist-scout-brief.md"
        self.addCleanup(os.environ.pop, "SCOUT_BRIEF_PATH")
        self.assertEqual(len(scout_brief.load_scout_brief(self._write(SAMPLE_BRIEF))["trends"]), 4)

    def test_real_brief_counts(self):
        # The real brief shipped in the repo: 6 + 6 + 8 angles, 30 handles.
        repo_brief = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "scout", "scout-full-brief-2026-11-20.md",
        )
        if not os.path.exists(repo_brief):
            self.skipTest("repo scout brief not present next to the tests")
        got = scout_brief.load_scout_brief(repo_brief)
        self.assertEqual({k: len(v) for k, v in got.items() if k in scout_brief.ACCOUNTS},
                         {"studentswork.kz": 6, "esse.slaid.kz": 6, "pedagog_mektebi": 8})
        self.assertEqual(len(got["trends"]), 20)
        self.assertEqual(len(got["watchlist"]), 30)
        self.assertIn("diplom.03.kz", got["watchlist"])  # the 9 369-like viral account


class TestBriefDateAndAge(unittest.TestCase):
    def _write_named(self, text, name, mtime=None):
        import shutil
        d = tempfile.mkdtemp(prefix="scout_brief_test_")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_date_from_filename_and_age(self):
        import datetime
        path = self._write_named(SAMPLE_BRIEF, "scout-full-brief-2026-11-20.md")
        got = scout_brief.load_scout_brief(path)
        self.assertEqual(got["brief_date"], "2026-11-20")
        self.assertEqual(got["age_days"], (datetime.date.today() - datetime.date(2026, 11, 20)).days)

    def test_file_without_date_age_from_mtime(self):
        import datetime
        import time
        three_days_ago = time.time() - 3 * 86400
        path = self._write_named(SAMPLE_BRIEF, "scout-full-brief.md", mtime=three_days_ago)
        got = scout_brief.load_scout_brief(path)
        self.assertIsNone(got["brief_date"])
        self.assertEqual(got["age_days"], 3)

    def test_missing_and_empty_still_empty_dict(self):
        self.assertEqual(scout_brief.load_scout_brief("/tmp/does-not-exist-scout-brief.md"), {})
        self.assertEqual(scout_brief.load_scout_brief(self._write_named("   \n", "scout-full-brief.md")), {})

    def test_real_brief_date(self):
        import datetime
        repo_brief = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "scout", "scout-full-brief-2026-11-20.md",
        )
        if not os.path.exists(repo_brief):
            self.skipTest("repo scout brief not present next to the tests")
        got = scout_brief.load_scout_brief(repo_brief)
        self.assertEqual(got["brief_date"], "2026-11-20")
        self.assertEqual(got["age_days"], (datetime.date.today() - datetime.date(2026, 11, 20)).days)


class TestScoutFallbackContract(unittest.TestCase):
    """The bot.py integration contract: {} is falsy, so `or []` falls back."""

    def test_empty_dict_is_falsy_for_fallback(self):
        brief = scout_brief.load_scout_brief("/tmp/does-not-exist-scout-brief.md")
        angles = brief.get("studentswork.kz") or []
        self.assertEqual(angles, [])
        self.assertFalse(brief.get("trends"))


if __name__ == "__main__":
    unittest.main()
