"""Tests for quality_gate.py blocking real-world Threads production failures."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import accounts
import quality_gate as qg


class TestQualityGate(unittest.TestCase):
    def test_editor_refusal_leak_blocked(self):
        # Actual leaked output published on @studentswork.kz (Df6eJp9mx76)
        leaked = (
            "Мәтін жоқ — тек сипаттама берілген сияқты. Өңдеу керек толық пост мәтінін жіберсең, "
            "қатесіз тексеріп беремін"
        )
        self.assertTrue(qg.editor_leak(leaked))
        self.assertTrue(qg.hard_problems(leaked, own_account="studentswork.kz", profiles=accounts.PROFILES))

        # Genuine WhatsApp channel instruction with 'жібер' must NOT false-positive
        valid_cta = "Курстық жұмыс керек болса, профильдегі WhatsApp сілтемесіне тақырыбыңды жібер"
        self.assertEqual(qg.editor_leak(valid_cta), [])
        self.assertEqual(qg.hard_problems(valid_cta, own_account="studentswork.kz", profiles=accounts.PROFILES), [])

    def test_mid_word_and_dangling_cutoffs_blocked(self):
        broken_samples = [
            "Пайдалы құралдар:\n6) Canva — а",
            "Студенттер бір-бі",
            "Жұмысты уақытында біз 100% ав",
            "Қиналсаң жаза сал, біз",
            "Сессияға дайындық: Үлгер",
            "Жақсы презентация жасау үшін ең бастысы сө",
            "Комиссия алдында бір қы",
            "Дипломдық жұмысты «ертең бітірем» деп жүріп (әлі ашпаған",
        ]
        for s in broken_samples:
            probs = qg.looks_truncated(s)
            self.assertTrue(probs, f"Expected truncation catch for: {s!r}")
            hard = qg.hard_problems(s, own_account="studentswork.kz", profiles=accounts.PROFILES)
            self.assertTrue(hard, f"Expected hard_problems catch for: {s!r}")

        good_samples = [
            "Антиплагиаттан өту үшін сөз ауыстыру жеткіліксіз — құрылым мен дереккөз маңызды 📌",
            "Бұл Алматы",
            "Баға 84 000 ₸",
            "Сессия жақындап қалды ма",
            "Тапсырыс профильдегі WhatsApp-та",
            "Ашық сабақ пен ҚМЖ-ға тапсырыс қабылданады",
        ]
        for s in good_samples:
            self.assertEqual(qg.looks_truncated(s), [], f"False positive truncation on: {s!r}")

    def test_cut_on_conjunction_blocked(self):
        # Real cut-offs reported 27.11: the post stopped on a conjunction.
        for s in [
            "Курстық жұмысты біз жазып береміз, сендерге және",
            "Дедлайн жақын, бірақ",
            "Презентация керек пе немесе",
            "Мы поможем с курсовой и",
            "Напиши нам, что",
        ]:
            self.assertTrue(qg.looks_truncated(s), f"Expected truncation catch for: {s!r}")

    def test_normal_endings_without_dot_still_pass(self):
        # strip_line_dots removes the final dot, so these are normal posts.
        for s in [
            "Ең көп курстық жазатын мен",
            "Тапсырыс WhatsApp арқылы: studentswork.kz/order",
            "Сессияда бәріңе сәттілік",
            "Біз көмектесеміз",
            "Пишите в WhatsApp, поможем",
        ]:
            self.assertEqual(qg.looks_truncated(s), [], f"False positive truncation on: {s!r}")

    def test_ending_on_postposition_is_rejected_by_existing_tail_rule(self):
        # "Бәрі сен үшін" is a complete Kazakh sentence, but the older
        # quality_gate._DANGLING_TAIL_WORDS list (already on main) treats any
        # ending on "үшін" as cut off. This test records that behaviour so the
        # conflict stays visible: the new _DANGLING_WORDS set is not the cause.
        # If the team wants "…сен үшін" to pass, trim "үшін" from
        # _DANGLING_TAIL_WORDS in a separate change.
        self.assertTrue(qg.looks_truncated("Бәрі сен үшін"))

    def test_stub_thread_part_blocked(self):
        self.assertTrue(qg.stub_thread_part("Айта кетейін", is_tail=True))
        self.assertTrue(qg.stub_thread_part("Жалғасы:", is_tail=True))
        self.assertTrue(qg.hard_problems("Айта кетейін", is_tail=True, own_account="esse.slaid.kz", profiles=accounts.PROFILES))
        self.assertEqual(qg.stub_thread_part("Айта кетейін", is_tail=False), [])
        full_tail = "4) Дереккөздерді APA не ГОСТ стандартымен рәсімде — комиссия бірінші соған қарайды"
        self.assertEqual(qg.stub_thread_part(full_tail, is_tail=True), [])

    def test_instagram_only_leak_on_threads(self):
        leak1 = "Егер уақыт болмаса — біз жасаймыз, студенттер нәтижесі профильде тұр"
        leak2 = "Осы жазбаны сториске сал да досыңды белгіле"
        self.assertTrue(qg.instagram_only_leak(leak1))
        self.assertTrue(qg.instagram_only_leak(leak2))
        self.assertTrue(qg.hard_problems(leak1, own_account="esse.slaid.kz", profiles=accounts.PROFILES))

        explicit_ig = "Студенттер нәтижесі мен дайын слайдтар Instagram @esse.slaid.kz парақшасында тұр"
        self.assertEqual(qg.instagram_only_leak(explicit_ig), [])

    def test_ambiguous_antiplag_and_day_clock_repetition(self):
        ambig = "Дипломдық жұмыста 85% антиплагиат болса, қорғауға жібереді ме"
        self.assertTrue(any("антиплагиат пайызы" in p for p in qg.coherence_problems(ambig)))

        clear = "Түпнұсқалық 85%+ болып, ЖИ үлесі 10%-дан аспаса ғана қорғауға өтеді"
        self.assertEqual(qg.coherence_problems(clear), [])

        recent = ["Бейсенбі, 22:15 — ертең тапсыру керек слайдқа қарап отырсың"]
        rep = "Жұма, 21:40 — презентацияның бірінші слайды әлі бос тұр"
        probs = qg.repetition_problems(rep, recent, cta_allowed=True)
        self.assertTrue(any("апта күні + сағат" in p for p in probs))

    def test_foreign_brand_and_promo_isolation(self):
        # 84k scholarship must not appear on pedagog_mektebi or esse.slaid.kz
        sw_promo = "Ай сайынғы 84 000 ₸ стипендия ұтысына қатысып үлгер"
        self.assertTrue(qg.foreign_brand_hits(sw_promo, "pedagog_mektebi", accounts.PROFILES))
        self.assertTrue(qg.foreign_brand_hits(sw_promo, "esse.slaid.kz", accounts.PROFILES))
        self.assertEqual(qg.foreign_brand_hits(sw_promo, "studentswork.kz", accounts.PROFILES), [])

        # Epson printer promo belongs only to pedagog_mektebi
        pm_promo = "Кез келген тапсырыс берсеңіз, сыйлыққа Epson принтерін ұту мүмкіндігі бар"
        self.assertTrue(qg.foreign_brand_hits(pm_promo, "studentswork.kz", accounts.PROFILES))
        self.assertTrue(qg.foreign_brand_hits(pm_promo, "esse.slaid.kz", accounts.PROFILES))
        self.assertEqual(qg.foreign_brand_hits(pm_promo, "pedagog_mektebi", accounts.PROFILES), [])

    def test_fit_limit_and_looks_russian(self):
        long_text = (
            "Бірінші сөйлем толық әрі анық аяқталды.\n"
            "Екінші жол да нақты бір ойды береді.\n"
            + ("Артық ұзақ мәтін қосымша түсіндірме ретінде жазылған " * 12)
        )
        fitted = qg.fit_limit(long_text, limit=180)
        self.assertLessEqual(len(fitted), 180)
        self.assertEqual(qg.looks_truncated(fitted), [])
        self.assertIn("Екінші жол да нақты бір ойды береді", fitted)

        self.assertTrue(qg.looks_russian("Если не успеваете сдать дипломную работу к сроку, напишите нам в профиль"))
        self.assertFalse(qg.looks_russian("Антиплагиаттан өту үшін мәтінді қайта құрастырған дұрыс 📌"))

    def test_gamma_recommendation_blocked_for_esse(self):
        # Recommending Gamma contradicts esse.slaid.kz handmade positioning.
        self.assertTrue(qg.gamma_recommendation("Gamma-мен жасап көр, тегін", "esse.slaid.kz"))
        self.assertTrue(qg.hard_problems("Gamma-мен жасап көр, тегін", "post", "esse.slaid.kz", accounts.PROFILES))

    def test_gamma_negative_mention_still_passes(self):
        # Negative mentions ("Gamma-сыз", "комиссия таниды") must NOT block.
        ok = "Gamma-мен жасалған слайдты комиссия 5 секундта таниды, біз қолмен жинаймыз"
        self.assertEqual(qg.gamma_recommendation(ok, "esse.slaid.kz"), [])
        self.assertEqual(qg.hard_problems(ok, "post", "esse.slaid.kz", accounts.PROFILES), [])
        # Other accounts are not guarded.
        self.assertEqual(qg.gamma_recommendation("Gamma-мен жасап көр", "studentswork.kz"), [])


class TestPriceCheck(unittest.TestCase):
    def test_allowed_amount_passes(self):
        self.assertEqual(qg.price_problems("Дипломдық жұмыс 150 000 ₸ тұрады.", {"150000"}), [])
        self.assertEqual(qg.price_problems("Бағасы 990 тг.", {"990"}), [])
        self.assertEqual(qg.price_problems("Стипендия 84 000 теңге.", {"84000"}), [])

    def test_disallowed_amount_blocked(self):
        probs = qg.price_problems("Дипломдық жұмыс 200 000 ₸ тұрады.", {"150000"})
        self.assertTrue(probs)
        self.assertTrue(any("баға прайста жоқ" in p for p in probs))
        self.assertTrue(any("200 000" in p for p in probs))

    def test_empty_allowed_set_blocks_everything(self):
        self.assertTrue(qg.price_problems("Баға 990 ₸.", set()))
        self.assertTrue(qg.price_problems("Баға 150 000 ₸.", set()))

    def test_amounts_without_currency_ignored(self):
        self.assertEqual(qg.price_problems("150 000 студент оқиды.", set()), [])
        self.assertEqual(qg.price_problems("2026 жылы 150 000 адам келді.", set()), [])
        self.assertEqual(qg.price_problems("Түпнұсқалық 85% болды.", set()), [])

    def test_spaces_in_amount_are_normalized(self):
        # "150 000" == "150000" both ways.
        self.assertEqual(qg.price_problems("Баға 150 000 ₸.", {"150000"}), [])
        self.assertEqual(qg.price_problems("Баға 150000 ₸.", {"150 000"}), [])
        self.assertEqual(qg.price_problems("Баға 1 500 000 ₸.", {"1500000"}), [])

    def test_year_before_price_not_merged(self):
        self.assertEqual(qg.price_problems("2026 150 000 ₸.", {"150000"}), [])

    def test_hard_problems_price_param(self):
        text = "Дипломдық жұмыс 200 000 ₸ тұрады."
        # None (default): check off, old behaviour — no price problem.
        self.assertEqual(qg.hard_problems(text, own_account="studentswork.kz",
                                          profiles=accounts.PROFILES), [])
        # Allowed: passes.
        self.assertEqual(qg.hard_problems(text, own_account="studentswork.kz",
                                          profiles=accounts.PROFILES,
                                          allowed_prices={"200000"}), [])
        # Disallowed: blocks.
        probs = qg.hard_problems(text, own_account="studentswork.kz",
                                 profiles=accounts.PROFILES,
                                 allowed_prices={"150000"})
        self.assertTrue(any("баға прайста жоқ" in p for p in probs))
        # Empty set: blocks any sum.
        probs = qg.hard_problems(text, own_account="studentswork.kz",
                                 profiles=accounts.PROFILES,
                                 allowed_prices=set())
        self.assertTrue(any("баға прайста жоқ" in p for p in probs))


if __name__ == "__main__":
    unittest.main()
