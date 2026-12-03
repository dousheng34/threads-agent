"""Tests for campaigns.py, editorial_schedule.py, and photo_studio.py visual rendering."""
import datetime
import os
import sys
import tempfile
import unittest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import accounts
import campaigns
import editorial_schedule as es
import photo_studio as ps


class TestCampaignsAndSchedule(unittest.TestCase):
    def test_active_campaigns_and_auto_stop(self):
        # 2026-11-20: 11 days left before 2026-12-01
        sw = campaigns.active_campaigns("studentswork.kz", datetime.date(2026, 11, 20))
        self.assertEqual(len(sw), 1)
        self.assertEqual(sw[0]["id"], "stipend_84k")
        self.assertEqual(sw[0]["days_left"], 11)
        self.assertIn("11 күн қалды", sw[0]["countdown"])

        pm = campaigns.active_campaigns("pedagog_mektebi", datetime.date(2026, 11, 20))
        self.assertEqual(len(pm), 1)
        self.assertEqual(pm[0]["id"], "epson_printer")
        self.assertEqual(pm[0]["days_left"], 11)

        # esse.slaid.kz has no giveaway campaign
        self.assertEqual(campaigns.active_campaigns("esse.slaid.kz", datetime.date(2026, 11, 20)), [])

        # Final day 2026-12-01 is still active (days_left == 0)
        sw_last = campaigns.active_campaigns("studentswork.kz", datetime.date(2026, 12, 1))
        self.assertEqual(len(sw_last), 1)
        self.assertEqual(sw_last[0]["days_left"], 0)
        self.assertEqual(sw_last[0]["countdown"], "бүгін соңғы күн")

        # Day after end_date auto-stops cleanly!
        self.assertEqual(campaigns.active_campaigns("studentswork.kz", datetime.date(2026, 12, 2)), [])
        self.assertEqual(campaigns.active_campaigns("pedagog_mektebi", datetime.date(2026, 12, 2)), [])

    def test_promo_cadence_and_brief(self):
        now_dt = datetime.datetime(2026, 11, 20, 14, 0, tzinfo=campaigns.ALMATY)
        now_ts = now_dt.timestamp()
        # Daily cadence while active (12h minimum spacing)
        self.assertTrue(campaigns.should_publish_promo_slot("studentswork.kz", now_dt.date(), last_promo_ts=0, now_ts=now_ts))
        self.assertFalse(campaigns.should_publish_promo_slot("studentswork.kz", now_dt.date(), last_promo_ts=now_ts - 6 * 3600, now_ts=now_ts))
        self.assertTrue(campaigns.should_publish_promo_slot("studentswork.kz", now_dt.date(), last_promo_ts=now_ts - 13 * 3600, now_ts=now_ts))
        self.assertFalse(campaigns.should_publish_promo_slot("studentswork.kz", datetime.date(2026, 12, 2), last_promo_ts=0, now_ts=now_ts))

        late_dt = datetime.datetime(2026, 11, 28, 14, 0, tzinfo=campaigns.ALMATY)
        late_ts = late_dt.timestamp()
        self.assertTrue(campaigns.should_publish_promo_slot("pedagog_mektebi", late_dt.date(), last_promo_ts=late_ts - 14 * 3600, now_ts=late_ts))

        brief = campaigns.promo_brief("studentswork.kz", now_dt.date())
        self.assertIsNotNone(brief)
        self.assertEqual(brief["kind"], "ұтыс-пост")
        self.assertEqual(brief["promo_meta"]["hero_stat"], "84 000 ₸")
        self.assertIn("11 КҮН ҚАЛДЫ", brief["promo_meta"]["countdown"])
        self.assertIn("ПО ФАКТУ", brief["brief"])
        self.assertTrue(campaigns.service_promo_addon("pedagog_mektebi", now_dt.date()))
        self.assertEqual(campaigns.service_promo_addon("studentswork.kz", datetime.date(2026, 12, 5)), "")

    def test_editorial_schedule_non_colliding_all_siblings(self):
        day = datetime.date(2026, 11, 20)
        cfg = ["studentswork.kz", "pedagog_mektebi", "esse.slaid.kz"]
        sched = es.all_times(day, cfg, accounts.PROFILES)
        self.assertEqual(set(sched.keys()), set(cfg))
        self.assertEqual(es.posts_per_day(), 6)
        all_t = []
        for acct, slots in sched.items():
            self.assertEqual(len(slots), 6)
            for a, b in zip(slots, slots[1:]):
                self.assertGreaterEqual((b - a) / 60, es.min_gap_min() - 1)
            all_t.extend(slots)
        all_t.sort()
        for a, b in zip(all_t, all_t[1:]):
            self.assertGreaterEqual((b - a) / 60, es.collide_min(), "Sibling accounts collided within 18 minutes")

        # 6-slot 3+3 daily mix for studentswork.kz (active giveaway): 1 photo + 2 useful (=3 value), 2 service + 1 promo (=3 service)
        times = sched["studentswork.kz"]
        text_slots, roles, car_t = es.assign_roles(
            "studentswork.kz", day, times, carousel=False, rubric=False, last_promo_ts=0,
            now_ts=datetime.datetime(2026, 11, 20, 8, 0, tzinfo=campaigns.ALMATY).timestamp(),
        )
        self.assertIsNone(car_t)
        vals = list(roles.values())
        self.assertEqual(vals.count("photo"), 1)
        self.assertEqual(vals.count("useful"), 2)
        self.assertEqual(vals.count("service"), 2)
        self.assertEqual(vals.count("promo"), 1)

        # 6-slot 3+3 daily mix for esse.slaid.kz (no giveaway): 1 photo + 2 useful (=3 value), 3 service (=3 service)
        _, roles_es, _ = es.assign_roles("esse.slaid.kz", day, sched["esse.slaid.kz"], carousel=False, rubric=False)
        vals_es = list(roles_es.values())
        self.assertEqual(vals_es.count("photo"), 1)
        self.assertEqual(vals_es.count("useful"), 2)
        self.assertEqual(vals_es.count("service"), 3)

        # due_slot prevents stale catch-up bursts
        plan = {"slots": [1000, 2000, 3000], "done": [], "skipped": []}
        self.assertEqual(es.due_slot(plan, now_ts=3100, max_late=10), 3000)
        self.assertEqual(plan["skipped"], [1000, 2000])
        self.assertIsNone(es.due_slot(plan, now_ts=3150, max_late=10))

    def test_strict_one_photo_per_day_and_boot_post_parser(self):
        import bot
        import server
        from unittest import mock

        today = datetime.datetime.now(bot.ALMATY).date().isoformat()
        bot.kv_set("photo_done_" + today, "")
        bot.kv_set("car_done_" + today, "")
        with mock.patch.dict(os.environ, {"PUBLIC_URL": "https://example.up.railway.app", "IMG_RATIO": "0.5"}), \
                mock.patch.object(bot, "is_biz", return_value=True), \
                mock.patch.object(bot._photo_mgr, "_is_biz", return_value=True):
            for non_photo_role in ("trend", "useful", "service", "promo", "rubric"):
                bot.LAST_META["role"] = non_photo_role
                self.assertFalse(bot.want_image("пайдалы тізім"), f"Role {non_photo_role} must not attach photo")
            bot.LAST_META["role"] = "photo"
            self.assertTrue(bot.want_image("фото-пост"))
            bot.kv_set("photo_done_" + today, "pid_1")
            self.assertFalse(bot.want_image("фото-пост"), "Second photo on same day must be blocked")
            bot.kv_set("photo_done_" + today, "")

        spec = "20261120_live1:studentswork.kz=photo,pedagog_mektebi=useful,esse.slaid.kz=service"
        self.assertEqual(server._parse_boot_post(spec, "studentswork.kz"), ("20261120_live1", "photo"))
        self.assertEqual(server._parse_boot_post(spec, "pedagog_mektebi"), ("20261120_live1", "useful"))
        self.assertEqual(server._parse_boot_post(spec, "esse.slaid.kz"), ("20261120_live1", "service"))
        self.assertEqual(server._parse_boot_post("", "studentswork.kz"), ("", ""))

    def test_photo_studio_renders_all_themes_and_layouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief_sw = campaigns.promo_brief("studentswork.kz", datetime.date(2026, 11, 20))
            iid_promo = ps.render_card(
                "84 000 ₸ стипендия ұтысына 11 күн қалды\nКез келген оқу жұмысына тапсырыс бер де нөмір ал",
                tmp,
                theme="studentswork",
                handle="@studentswork.kz",
                kind="ұтыс-пост",
                topic=brief_sw["topic"],
                promo_meta=brief_sw["promo_meta"],
            )
            iid_split = ps.render_card(
                "Антиплагиаттан неге құлайды:\n1) Синонимайзер мәтінді бұзады\n2) ЖИ шаблондары бірден көрінеді\n3) Дереккөзсіз бөлімдер өтпейді",
                tmp,
                theme="pedagog",
                handle="@pedagog_mektebi",
                kind="инсайт-разбор",
                topic="ҚМЖ және әдістеме",
            )
            iid_poster = ps.render_card(
                "Оқытушы Gamma слайдын 5 секундта танып қояды\nҚолмен жиналған слайд пен шаблонның айырмашылығы",
                tmp,
                theme="esse",
                handle="@esse.slaid.kz",
                kind="инсайт-разбор",
                topic="Презентация дизайны",
            )
            # Forced editorial paper card + tenge symbol test in Playfair path
            iid_card = ps.render_card(
                "990 ₸ бастапқы черновик — тәуекелсіз тексеріп көр",
                tmp,
                theme="studentswork",
                handle="@studentswork.kz",
                photo_path="missing_nonexistent.jpg",
            )
            for iid in (iid_promo, iid_split, iid_poster, iid_card):
                self.assertTrue(iid)
                p = os.path.join(tmp, f"{iid}.png")
                self.assertTrue(os.path.exists(p))
                with Image.open(p) as im:
                    self.assertEqual(im.size, (1080, 1350))


if __name__ == "__main__":
    unittest.main()
