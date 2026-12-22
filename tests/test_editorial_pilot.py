import contextlib
import datetime
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from agents import editorial_insights as ei
import bot
import evolve
import editorial_schedule as es


class EditorialPilot(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(bot, 'DB_FILE', os.path.join(folder, 'fixture.db')))
        self.enterContext(patch.dict(os.environ, EDITORIAL_PILOT_ACCOUNTS='demo', POSTS_PER_DAY='6', MAX_POSTS_PER_DAY='5'))
        self.enterContext(patch('requests.sessions.Session.request', side_effect=AssertionError('no network')))
        self.conn = self.enterContext(contextlib.closing(bot.db()))

    def test_account_and_schedule(self):
        day = datetime.date(2026, 12, 22)
        self.assertEqual(len(es.plan_times('demo', day)), 5)
        self.assertEqual(len(es.plan_times('other', day)), 6)
        self.assertFalse(ei.report(None, 'other', [], 0)['enabled'])

    def test_niche_rejects_self_and_repetitions(self):
        rows = [('demo','қорғау'), ('anna','қорғау'), ('@Anna','қорғау')]
        self.assertEqual(ei.niche_signals(rows,'demo',['қорғау']), {})
        self.assertEqual(ei.niche_signals(rows+[('b','Қорғау!')],'demo',['қорғау']), {'қорғау':2})

    def test_paid_beats_popular_and_repeated_marks_do_not_count_twice(self):
        now = 10000000
        for i in range(6):
            bot.db_exec('INSERT INTO posts(id,ts,stats_ts,kind,views,replies) VALUES(?,?,?,?,?,?)',
                        (str(i),now-2*ei.DAY,now,'tips' if i<3 else 'demo',100,50 if i<3 else 1))
        for step in ['lead','paid','paid','lead']:
            ei.record_outcome(self.conn,'demo','4','ref1',step)
        for post in ('1', 'unknown'):
            with self.assertRaises(ValueError):
                ei.record_outcome(self.conn,'demo',post,'ref1','paid')
        with self.assertRaises(PermissionError):
            ei.record_outcome(self.conn,'other','4','ref2','paid')
        report=ei.report(bot.db_rows,'demo',[],now)
        self.assertEqual(report['formats']['demo']['paid'],1)
        self.assertEqual(ei.choose(report,['tips','demo'],['p','q'],[],['p']),('demo','q'))
        self.assertEqual(ei.choose(report,['tips','demo'],['p'],['demo']),('tips','p'))

    def test_negative_not_success(self):
        convo=[dict(id='a',username='user',text='Сұрақ'),dict(id='b',username='bot',text='Мысал жауап',replied_to={'id':'a'})]
        for text in ('Рахмет, түсінбедім','Спасибо, не нужно', 'Қанша рет айттым, керек емес'):
            save=Mock()
            self.assertFalse(evolve.detect_reply_conversion(convo,dict(text=text,username='user',replied_to={'id':'b'}),'bot',save))
            save.assert_not_called()

    def test_draft_approval_restores_origin_once(self):
        sources=bot._draft_sources(dict(question_id='Q',case_id='C',trend_id=5,idea_index=0))
        did=bot.db_insert('INSERT INTO draft_posts(role,text,tag,source_meta) VALUES(?,?,?,?)',('useful','Example','topic',sources))
        def publish(text,role,meta):
            self.assertEqual(meta['question_id'],'Q')
            self.assertEqual(meta['case_id'],'C')
            self.assertEqual(meta['trend_id'],5)
            self.assertEqual(meta['idea_index'],0)
            self.assertFalse(bot.cmd_publish_draft(did)['ok'])
            return {'published':'abc'}
        with patch.object(bot,'_publish_ready_post',side_effect=publish) as send:
            self.assertTrue(bot.cmd_publish_draft(did)['ok'])
            self.assertFalse(bot.cmd_publish_draft(did)['ok'])
            send.assert_called_once()

    def test_old_draft_unknown_outcome_stops_retry(self):
        did=bot.db_insert("INSERT INTO draft_posts(text,tag) VALUES('Example','topic')")
        with patch.object(bot,'_publish_ready_post',side_effect=TimeoutError) as send:
            self.assertEqual(bot.cmd_publish_draft(did)['status'], 'needs_review')
            self.assertEqual(bot.draft_review()[0][0], did)
            self.assertTrue(bot.draft_review(did, 'published')['ok'])
            self.assertFalse(bot.draft_review(did, 'rejected')['ok'])
            self.assertFalse(bot.draft_review())
            self.assertFalse(bot.cmd_publish_draft(did)['ok'])
            send.assert_called_once()

    def test_missing_shares_preserves_previous_reading(self):
        bot.db_exec("INSERT INTO posts(id,shares,shares_known) VALUES('p',7,1)")
        with patch.object(bot,'g',side_effect=[{'data':[{'id':'p'}]},ValueError(),{'data':[{'name':'views','values':[{'value':201}]}]}]), patch.object(bot,'mark_deleted'):
            bot.cmd_stats(full=False)
        self.assertEqual(bot.db_rows('SELECT views,shares,shares_known FROM posts'),[(201,7,0)])
