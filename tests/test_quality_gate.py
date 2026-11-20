"""Quality gate: complete endings, no editor notes, coherent voice, no repeats, account separation, fail closed.

The truncated texts and the leaked reply below are the real ones seen on the public profiles (Nov 2026 audit).
"""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="threads_gate_test_"))
os.environ.setdefault("THREADS_ACCOUNT", "studentswork.kz")
os.environ.setdefault("CLAUDE_API_KEY", "test-claude-key")
os.environ.setdefault("THREADS_ACCESS_TOKEN", "test-threads-token")
os.environ.setdefault("THREADS_USER_ID", "123456")

import accounts  # noqa: E402
import bot  # noqa: E402
import carousel  # noqa: E402
import evolve  # noqa: E402
import quality_gate as qg  # noqa: E402

REAL_TRUNCATED = [
    "Рубежка ертең, ал конспект әлі ашылмаған 😅\nҮлгермесең, жаза сал, біз",
    "Курстық жұмыстың соңғы аптасы. Бір кеңес: жаңа тақырып ашпа Үлгер",
    "Слайдты тапсырар алдында өзің қарайтын бір қы",
    "Аттестацияға дейін ҚМЖ мен сценарий папкасы бір-бі",
]
REAL_LEAK = "Мәтін жартылай ғана берілген… Толық нұсқасын жібере аласың ба?"

GOOD_TEXTS = [
    "Жетекші: «Қашан жібересің?»\nМен: «Жексенбіде»\nЖексенбі түні құжатта әлі титул беті ғана тұр 🙈",
    "Таратпаны 2–3 дана артық шығар, бір бала міндетті түрде жоғалтады",
    "Түннің бәрін оқуға жұмсама. Ең қиын тақырыпты кешке қайталап, ұйықтауға уақыт қалдыр",
    "Курстық жұмыс керек болса, WhatsApp арқылы жаз: studentswork.kz/order",
    "Сабақ жоспарын сақтап ал",
    "Біз Алматыда",
]
GOOD_QUESTIONS = [            # ordinary questions to readers must never be blocked
    "Қанша бет керек, қашан тапсырасыз?",
    "Сен қай курста оқисың?",
    "Бір сабақта әр баланы бағалап үлгеру шынымен қиын. Сіз қалай үлгересіз?",
    "Толық нұсқасын WhatsApp-қа жіберіңіз, қарап берейік",
    "Жетекшіге жоспар жіберерде хатқа не жазамын?",
]


class TestTruncation(unittest.TestCase):
    def test_real_truncated_posts_are_blocked(self):
        for t in REAL_TRUNCATED:
            self.assertTrue(qg.hard_problems(t, "post"), t)

    def test_complete_posts_pass(self):
        for t in GOOD_TEXTS:
            self.assertEqual(qg.hard_problems(t, "post"), [], t)

    def test_fit_limit_never_cuts_inside_a_word(self):
        short = "Бір ой. Екінші ой"
        self.assertEqual(qg.fit_limit(short, 500), short)
        lines = "\n".join(f"{i}. Нақты қадам туралы толық сөйлем осында тұр" for i in range(1, 20))
        out = qg.fit_limit(lines, 500)
        self.assertTrue(len(out) <= 500 and out)
        self.assertTrue(all(l.endswith("тұр") for l in out.split("\n")))
        self.assertEqual(qg.fit_limit("а" * 900, 500), "")      # cannot fit cleanly -> nothing, not a stump

    def test_over_limit_is_hard_problem(self):
        self.assertTrue(qg.hard_problems("сөз " * 200, "post"))


class TestEditorLeak(unittest.TestCase):
    def test_real_leak_blocked_as_reply_and_post(self):
        self.assertTrue(qg.editor_leak(REAL_LEAK))
        self.assertTrue(qg.hard_problems(REAL_LEAK, "reply"))
        self.assertTrue(qg.hard_problems(REAL_LEAK, "post"))

    def test_other_meta_notes(self):
        for t in ("Түзетілген нұсқа:\nДиплом жазу оңай емес", "Вот исправленный вариант: курсовая за 3 дня",
                  "Берілген мәтін тым ұзын, қысқарттым", "Here is the revised text: hi"):
            self.assertTrue(qg.editor_leak(t), t)

    def test_good_questions_retained(self):
        for t in GOOD_QUESTIONS:
            self.assertEqual(qg.hard_problems(t, "reply"), [], t)
            self.assertEqual(qg.editor_leak(t), [], t)

    def test_before_after_post_is_not_a_leak(self):
        t = "Слайдтағы ауыр сөйлем: «Зерттеудің өзектілігі маңызды болып табылады»\nҚысқа нұсқасы: «Неге қазір: ереже 2024 жылы өзгерді»"
        self.assertEqual(qg.editor_leak(t), [])


class TestCoherence(unittest.TestCase):
    def test_speaker_switch(self):
        self.assertTrue(qg.coherence_problems("Жетекші: Қашан?\nМен: Жексенбіге дейін жібереміз"))
        self.assertEqual(qg.coherence_problems(GOOD_TEXTS[0]), [])

    def test_antiplagiat_percent_must_be_named(self):
        self.assertTrue(qg.coherence_problems("Антиплагиатта 12% шықты, жетекші риза емес"))
        self.assertEqual(qg.coherence_problems("Антиплагиатта ұқсастық үлесі 12% шықты"), [])
        self.assertEqual(qg.coherence_problems("Түпнұсқалық көрсеткіші 78%, антиплагиат өтті"), [])
        q = "антиплагиатты қалай көтеремін, 40% шықты"     # a reader's quoted question keeps its own numbers
        self.assertEqual(qg.coherence_problems(q + " дейсің ғой. Бізде 2 күн кетеді", quoted=q), [])

    def test_glued_russian_clause_vs_natural_mixing(self):
        self.assertTrue(qg.coherence_problems("на проверке 2-тоқсан ҚМЖ у нас обычно наоборот"))
        self.assertEqual(qg.coherence_problems("Реально қиын ғой, дедлайн ертең, отчёт әлі жоқ"), [])
        self.assertEqual(qg.coherence_problems("У нас обычно КСП проверяют в пятницу, это жесть"), [])


class TestRepetition(unittest.TestCase):
    RECENT = ["Жетекші: қанша бет?\nМен: титул дайын 😅\nWhatsApp арқылы жаз: studentswork.kz/order",
              "Сессия жақын\nWhatsApp арқылы жаз: studentswork.kz/order",
              "Жетекші: қашан?\nМен: ертең\nWhatsApp арқылы жаз: studentswork.kz/order"]

    def test_cta_and_dialogue_repeat_flagged(self):
        t = "Жетекші: дайын ба?\nМен: әрине жоқ\nWhatsApp арқылы жаз: studentswork.kz/order"
        probs = qg.repetition_problems(t, self.RECENT, cta_allowed=False)
        self.assertTrue(any("WhatsApp" in p for p in probs))
        self.assertTrue(any("диалог" in p for p in probs))

    def test_fresh_format_passes(self):
        t = "Жетекшіге жоспар жіберерде хаттың бірінші сөйлемі: «Екі тараудың жоспарын жібердім, қай жерін өзгертейін?»"
        self.assertEqual(qg.repetition_problems(t, self.RECENT, cta_allowed=False), [])

    def test_same_phrase_three_times(self):
        recent = ["мәселе пайызда емес мәтінде", "тағы да мәселе пайызда емес мәтінде, ойлан"]
        self.assertTrue(qg.repetition_problems("Иә, мәселе пайызда емес мәтінде", recent))


class TestAccountSeparation(unittest.TestCase):
    def test_sibling_brand_blocked(self):
        profs = accounts.PROFILES
        self.assertTrue(qg.foreign_brand_hits("Тапсырыс: studentswork.kz/order", "esse.slaid.kz", profs))
        self.assertEqual(qg.foreign_brand_hits("Тапсырыс: studentswork.kz/order", "studentswork.kz", profs), [])
        self.assertTrue(qg.hard_problems("Бізге жаз, @pedagog_mektebi көмектеседі", "post", "studentswork.kz", profs))

    def test_shared_brain_strips_sibling_brand(self):
        d = tempfile.mkdtemp()
        evolve.share_win(d, "studentswork.kz", "winner", "студенттік әзіл", "Жетекші: қашан? Мен: ертең 😅 studentswork.kz/order @studentswork.kz", "x", 9)
        block = evolve.shared_wins_block(d, exclude_account="esse.slaid.kz")
        self.assertNotIn("studentswork", block.lower())
        self.assertIn("Жетекші", block)


class TestFailClosed(unittest.TestCase):
    def test_publish_refuses_and_never_calls_threads(self):
        with mock.patch("bot.token", return_value="t"), mock.patch("bot.requests.post") as m_post, \
             mock.patch("bot.log_event"):
            for t in REAL_TRUNCATED + [REAL_LEAK, "сөз " * 200]:
                with self.assertRaises(bot.PublishBlocked):
                    bot.publish(t, reply_to="c1" if t == REAL_LEAK else None)
            self.assertFalse(m_post.called)

    def test_publish_good_text_goes_through(self):
        resp = mock.Mock(ok=True, status_code=200); resp.json.return_value = {"id": "1"}; resp.raise_for_status = lambda: None
        with mock.patch("bot.token", return_value="t"), mock.patch("bot.requests.post", return_value=resp) as m_post, \
             mock.patch("bot.time.sleep"):
            self.assertEqual(bot.publish(GOOD_QUESTIONS[0], reply_to="c1"), "1")
            self.assertTrue(m_post.called)

    def test_reviewed_editor_note_twice_returns_empty(self):
        with mock.patch("bot.claude", return_value=REAL_LEAK), mock.patch("bot.log_event"):
            self.assertEqual(bot.reviewed("Рубежка ертең, конспект дайын ба?", "ctx"), "")

    def test_reviewed_recovers_on_retry(self):
        answers = iter([REAL_LEAK, "Рубежка ертең, конспект дайын ба?"])
        with mock.patch("bot.claude", side_effect=lambda *a, **k: next(answers)), mock.patch("bot.log_event"):
            self.assertEqual(bot.reviewed("Рубежка ертең, конспект дайын ба?", "ctx"), "Рубежка ертең, конспект дайын ба?")

    def test_reviewed_keeps_good_question(self):
        q = "Жетекшіге жоспар жіберерде хатқа не жазамын?"
        with mock.patch("bot.claude", return_value=q):
            self.assertEqual(bot.reviewed(q, "ctx"), q)

    def test_vision_check_without_answer_blocks(self):
        with mock.patch.dict(os.environ, {"CAROUSEL_VISION": "1"}), \
             mock.patch("bot._car_preview_blocks", return_value=[]), mock.patch("bot.claude", return_value=""):
            self.assertTrue(bot.carousel_vision_check(["x.png"]))
        with mock.patch.dict(os.environ, {"CAROUSEL_VISION": "1"}), \
             mock.patch("bot._car_preview_blocks", return_value=[]), mock.patch("bot.claude", return_value='{"ok": true, "problems": []}'):
            self.assertEqual(bot.carousel_vision_check(["x.png"]), [])

    def test_invented_proof_rejected_real_case_allowed(self):
        spec = {"slides": [{"kind": "text", "proof": {"metric": "48% → 86%", "before": "a", "after": "b"}}]}
        with mock.patch("bot.db_rows", return_value=[]):
            self.assertTrue(bot._proof_problems(spec))
        with mock.patch("bot.db_rows", return_value=[("Клиент: түпнұсқалық 48% еді, түзеткен соң 86% болды",)]):
            self.assertEqual(bot._proof_problems(spec), [])


class TestCarouselFrame(unittest.TestCase):
    def _texts(self, theme, handle):
        drawn = []
        real = carousel.ImageDraw.ImageDraw.text

        def spy(self_d, xy, text, *a, **k):
            drawn.append(str(text))
            return real(self_d, xy, text, *a, **k)
        spec = {"handle": handle, "theme": theme, "seed": "s", "topic": "тест", "post_text": "x", "slides": [
            {"kind": "cover", "title": "Слайдтағы [ауыр] сөйлем", "subtitle": "Бір мысал"},
            {"kind": "text", "num": "01", "title": "Ауыр [сөйлем]", "body": "Бір тезис пен бір дәлел жеткілікті"},
            {"kind": "cta", "title": "Слайдты [біз] жинаймыз", "body": "Дипломдық презентация", "caption": "WhatsApp профильде"}]}
        with mock.patch.object(carousel.ImageDraw.ImageDraw, "text", spy):
            carousel.render_carousel(spec, tempfile.mkdtemp())
        return drawn

    def test_no_shared_technical_labels(self):
        for theme, handle in (("poster", "@studentswork.kz"), ("deck", "@esse.slaid.kz"), ("journal", "@pedagog_mektebi")):
            drawn = " | ".join(self._texts(theme, handle))
            for bad in ("КЕЛЕСІ", "САҚТАП АЛ ↘", "HANDCRAFTED", "// CTA", "SPECIMEN", "FIELD NOTE", "[ 01 /"):
                self.assertNotIn(bad, drawn, (theme, bad))

    def test_frames_differ_between_accounts(self):
        self.assertNotEqual(carousel.CHROME["poster"], carousel.CHROME["journal"])
        self.assertNotEqual(carousel.CHROME["deck"], carousel.CHROME["journal"])


class TestKazakhEditorOptional(unittest.TestCase):
    """kk_editor: second-model native-Kazakh wording pass. OFF by default; facts and entities must survive."""
    SRC_STUDENT = "Жетекші: «Қашан жібересің?»\nМен: «Жексенбіде»\nЖексенбі түні құжатта әлі титул беті ғана тұр 🙈"
    SRC_TEACHER = "Бір сабақта әр баланы бағалап үлгеру шынымен қиын. Мен 3 топқа бөліп, әр топқа 5 минут беремін"
    SRC_PRICE = "Курстық жұмыс 15 000 ₸-ден, мерзімі 3 күн. Тапсырыс: studentswork.kz/order"
    SRC_RU = "У нас ҚМЖ проверяют по пятницам, поэтому шаблон держу в Google Docs"

    def _resp(self, text):
        r = mock.Mock(); r.raise_for_status = lambda: None
        r.json.return_value = {"choices": [{"message": {"content": text}}]}
        return r

    def test_off_by_default_no_call(self):
        import kk_editor
        with mock.patch.dict(os.environ, {"KK_EDITOR": "", "OPENAI_API_KEY": "", "OPENAI_KK_MODEL": ""}), \
             mock.patch("kk_editor.requests.post") as m:
            self.assertFalse(kk_editor.enabled())
            self.assertEqual(kk_editor.polish(self.SRC_TEACHER), self.SRC_TEACHER)
            self.assertFalse(m.called)
            self.assertEqual(bot._kk_final(self.SRC_TEACHER, "педагог сұрағы"), self.SRC_TEACHER)

    def _on(self):
        return mock.patch.dict(os.environ, {"KK_EDITOR": "openai", "OPENAI_API_KEY": "test", "OPENAI_KK_MODEL": "test-model"})

    def test_good_edit_is_used_for_each_register(self):
        import kk_editor
        edits = {
            self.SRC_STUDENT: "Жетекші: «Қашан жібересің?»\nМен: «Жексенбіде»\nЖексенбі түні файлда әлі тек титул беті тұр 🙈",
            self.SRC_TEACHER: "Бір сабақта әр баланы бағалап үлгеру оңай емес. Мен балаларды 3 топқа бөлемін, әр топқа 5 минут",
            self.SRC_PRICE: "Курстық жұмыс 15 000 ₸-ден басталады, 3 күнде дайын. Тапсырыс: studentswork.kz/order",
            self.SRC_RU: "У нас ҚМЖ проверяют по пятницам, так что шаблон держу в Google Docs",
        }
        with self._on():
            for src, out in edits.items():
                with mock.patch("kk_editor.requests.post", return_value=self._resp(out)):
                    self.assertEqual(kk_editor.polish(src), out, src)
                    self.assertEqual(kk_editor.LAST["mode"], "openai")

    def test_lost_or_invented_facts_fall_back(self):
        import kk_editor
        bad = [
            (self.SRC_PRICE, "Курстық жұмыс арзан, 3 күнде дайын. Тапсырыс: studentswork.kz/order"),       # price lost
            (self.SRC_PRICE, "Курстық жұмыс 15 000 ₸-ден, 2 күнде дайын. Тапсырыс: studentswork.kz/order"),  # new number
            (self.SRC_PRICE, "Курстық жұмыс 15 000 ₸-ден, 3 күнде. Тапсырыс WhatsApp-та"),                    # link lost
            (self.SRC_RU, "Бізде ҚМЖ жұма сайын тексеріледі, шаблонды бұлтта сақтаймын"),                    # Google Docs lost
            (self.SRC_TEACHER, "Міне, түзетілген нұсқа: бағалау қиын, 3 топ, 5 минут"),                      # editor leak
            (self.SRC_TEACHER, "Бір сабақта әр баланы бағалап үлгеру қиын. Мен 3 топқа бөліп, әр топқа 5 минут бе"),  # cut
            (self.SRC_TEACHER, self.SRC_TEACHER + " " + "Бұл өте маңызды тәжірибе, оны әр ұстаз білуі керек деп ойлаймын" * 2),  # longer
        ]
        with self._on():
            for src, out in bad:
                with mock.patch("kk_editor.requests.post", return_value=self._resp(out)):
                    self.assertEqual(kk_editor.polish(src), src, out)
                    self.assertEqual(kk_editor.LAST["mode"], "fallback")

    def test_api_error_keeps_claude_text(self):
        import kk_editor
        with self._on(), mock.patch("kk_editor.requests.post", side_effect=RuntimeError("quota")):
            self.assertEqual(kk_editor.polish(self.SRC_STUDENT), self.SRC_STUDENT)
            self.assertEqual(kk_editor.LAST["mode"], "fallback")


class TestLengthAndEndings(unittest.TestCase):
    def test_budget_depends_on_format(self):
        story = "Түнгі екіде курстық жұмыстың соңғы бетін жазып отырмын, сосын ноутбук өшіп қалды. " * 4
        self.assertLess(bot.length_budget("қысқа вброс"), bot.length_budget("мини-оқиға"))
        self.assertTrue(bot.owner_rule_problems("Ой " * 60, "қысқа вброс"))
        self.assertFalse([p for p in bot.owner_rule_problems(story[:370], "мини-оқиға") if "ұзын" in p])

    def test_same_last_line_flagged(self):
        recent = ["Сессия жақын\nУақыт жетпесе, тақырыбыңды WhatsApp-қа жаз"]
        t = "Диплом тарауы қайтты ма\nУақыт жетпесе, тақырыбыңды WhatsApp-қа жаз"
        self.assertTrue(any("соңғы жол" in p for p in qg.repetition_problems(t, recent)))


if __name__ == "__main__":
    unittest.main()
