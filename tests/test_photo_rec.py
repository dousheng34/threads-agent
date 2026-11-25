"""Photo-rec tests (2026-11-20): pedagog_mektebi + esse.slaid.kz grow through
photos — morning visual slot, photo rotation, 28-word carousel slides,
photo-post format with hook + one concrete service + one WhatsApp CTA.
studentswork.kz must be untouched by the photo-rec rules.
Env is set BEFORE importing bot (same pattern as tests/test_audit_fixes.py).
"""
import datetime
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
os.environ["THREADS_ACCOUNT"] = "esse.slaid.kz"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import accounts  # noqa: E402
import bot  # noqa: E402
import carousel  # noqa: E402
import editorial_schedule as es  # noqa: E402
import photo_studio as ps  # noqa: E402


def _ts(day, hour, minute=0):
    dt = datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=es.ALMATY)
    return int(dt.timestamp())


def _times(day, hours):
    return sorted(_ts(day, h) for h in hours)


def _photo_hour(acct, day, hours):
    slots, roles, _car = es.assign_roles(acct, day, _times(day, hours))
    photo = [t for t in slots if roles.get(str(t)) == "photo"]
    assert len(photo) == 1, (acct, roles)
    return datetime.datetime.fromtimestamp(photo[0], es.ALMATY).hour


class TestPhotoRecAccounts(unittest.TestCase):
    def test_set_is_only_pedagog_and_esse(self):
        self.assertEqual(es.PHOTO_REC_ACCOUNTS, {"esse.slaid.kz", "pedagog_mektebi"})
        self.assertNotIn("studentswork.kz", es.PHOTO_REC_ACCOUNTS)


class TestAssignRolesPhotoMorning(unittest.TestCase):
    day = datetime.date(2026, 11, 18)  # Wednesday

    def test_esse_photo_slot_is_morning(self):
        self.assertIn(_photo_hour("esse.slaid.kz", self.day, [9, 12, 14, 17, 20]), (9, 10, 11))

    def test_pedagog_photo_slot_is_morning(self):
        self.assertIn(_photo_hour("pedagog_mektebi", self.day, [9, 12, 14, 17, 20]), (9, 10, 11))

    def test_studentswork_photo_slot_not_forced_morning(self):
        # Old behaviour kept: photo slot comes from the 11:00-20:00 peak.
        self.assertGreaterEqual(_photo_hour("studentswork.kz", self.day, [9, 12, 14, 17, 20]), 11)

    def test_photo_rec_falls_back_when_no_morning_slot(self):
        self.assertIn(_photo_hour("esse.slaid.kz", self.day, [13, 15, 18, 20, 22]), (13, 15, 18, 20, 22))


class TestCarouselSlotMorning(unittest.TestCase):
    def test_pedagog_carousel_slot_is_morning(self):
        now = datetime.datetime(2026, 11, 23, 8, 0, tzinfo=es.ALMATY)
        h = datetime.datetime.fromtimestamp(bot.carousel_slot(now, "pedagog_mektebi"), es.ALMATY).hour
        self.assertGreaterEqual(h, 9)
        self.assertLessEqual(h, 12)

    def test_studentswork_carousel_slot_unchanged_range(self):
        now = datetime.datetime(2026, 11, 24, 8, 0, tzinfo=es.ALMATY)
        h = datetime.datetime.fromtimestamp(bot.carousel_slot(now, "studentswork.kz"), es.ALMATY).hour
        self.assertGreaterEqual(h, 10)
        self.assertLessEqual(h, 22)


class TestPickPhotoAvoid(unittest.TestCase):
    def setUp(self):
        self.photos = tempfile.mkdtemp()
        for theme in ("esse", "pedagog"):
            d = os.path.join(self.photos, theme)
            os.makedirs(d)
            for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg"):
                with open(os.path.join(d, name), "wb") as fh:
                    fh.write(b"x")
        self._orig = ps.PHOTOS_DIR
        ps.PHOTOS_DIR = type(self._orig)(self.photos)
        # keyword map for esse points "keynote_desk.jpg" at slide keywords;
        # use the generic fallback path instead: hint with no keyword.
        self._orig_kw = ps.PHOTO_KEYWORDS["esse"]
        ps.PHOTO_KEYWORDS["esse"] = [("a.jpg", ("слайд",)), ("b.jpg", ("эссе",))]

    def tearDown(self):
        ps.PHOTOS_DIR = self._orig
        ps.PHOTO_KEYWORDS["esse"] = self._orig_kw

    def test_avoid_skips_recent_photo(self):
        got = ps.pick_photo("esse", hint_text="слайд", seed_key="s1", avoid=["a.jpg"])
        self.assertIsNotNone(got)
        self.assertNotEqual(got.name, "a.jpg")

    def test_avoid_all_falls_back_to_a_photo(self):
        got = ps.pick_photo("esse", hint_text="zzz", seed_key="s2",
                            avoid=["a.jpg", "b.jpg", "c.jpg", "d.jpg"])
        self.assertIsNotNone(got)
        self.assertIn(got.name, ("a.jpg", "b.jpg", "c.jpg", "d.jpg"))

    def test_no_avoid_keeps_keyword_match(self):
        got = ps.pick_photo("esse", hint_text="слайд", seed_key="s3")
        self.assertEqual(got.name, "a.jpg")


class TestCarouselLintWords(unittest.TestCase):
    def _spec(self, body_words):
        body = " ".join(f"сөз{i}" for i in range(body_words))
        slides = [
            {"kind": "cover", "kicker": "хук", "title": "Тақырып [хук]", "subtitle": "Қысқаша", "caption": "сақта"},
            {"kind": "text", "num": "01", "title": "Бірінші [ой]", "body": body},
            {"kind": "text", "num": "02", "title": "Екінші [ой]", "body": "Қысқа мәтін"},
            {"kind": "text", "num": "03", "title": "Үшінші [ой]", "body": "Қысқа мәтін"},
            {"kind": "cta", "kicker": "көмек", "title": "Бізге [жаз]", "body": "WhatsApp профильде", "caption": "жаз"},
        ]
        return {"handle": "@esse.slaid.kz", "theme": "esse", "seed": "t", "topic": "т",
                "post_text": "Қысқа мәтін", "tag": "т", "slides": slides}

    def test_slide_over_28_words_flagged(self):
        probs = carousel.lint_spec(self._spec(30))
        self.assertTrue(any("too many words" in p for p in probs), probs)

    def test_slide_within_28_words_passes(self):
        self.assertEqual(carousel.lint_spec(self._spec(10)), [])


class TestPhotoPostFormats(unittest.TestCase):
    def test_esse_photo_post_has_hook_service_cta_no_price(self):
        fmt = accounts.ESSE_FORMATS["фото-пост"]
        self.assertIn("хук", fmt)
        self.assertIn("esseslaid.kz/order", fmt)
        self.assertIn("Баға жазба", fmt)
        self.assertIn("ЖИ-генерация жоқ", fmt)

    def test_pedagog_photo_post_has_hook_service_cta_no_price(self):
        fmt = accounts.PEDAGOG_FORMATS["фото-пост"]
        self.assertIn("хук", fmt)
        self.assertIn("WhatsApp", fmt)
        self.assertIn("Баға жазба", fmt)
        self.assertIn("ҚМЖ", fmt)

    def test_studentswork_photo_post_unchanged(self):
        fmt = accounts.STUDENTSWORK_FORMATS["фото-пост"]
        self.assertNotIn("ФОТО-РЕК", fmt)
        self.assertNotIn("ЖИ-генерация жоқ", fmt)


if __name__ == "__main__":
    unittest.main()
