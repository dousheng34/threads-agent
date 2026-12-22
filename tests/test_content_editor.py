import datetime as dt
import sqlite3
from unittest.mock import Mock

import bot
import healthcheck
from agents import content_editor as editor


def test_market_patterns_not_competitor_copy():
    phrase = 'Дипломға дайындалғанда бірінші қадам қандай? Достарыңызбен бөлісіңіз, бұл өте маңызды'
    samples = editor.market_samples([('@DEMO', 'own'), ('@other', phrase), ('other', 'duplicate'), ('new', 'Сұрақ?')], 'demo')
    assert samples == [phrase, 'Сұрақ?']
    brief = editor.direction('demo', 'useful', samples)
    assert 'нақты сұрақ' in brief and phrase not in brief
    assert editor.problems('Мысал: ' + phrase, samples, 'useful')
    assert editor.problems('В современном мире так бывает', [], 'useful')
    assert not editor.problems('Үш бетке сыймаған ойды бір слайдқа неге сыйғызамыз?', samples, 'useful')


def test_meme_layout():
    text = 'Күту: Бүгін дипломды бітірем\nШындық: Файлдың атын ауыстырдым'
    assert not editor.problems(text, [], 'meme')
    assert editor.problems('Тек бірінші жол', [], 'meme')
    assert bot.photo_studio._classify_card(text)[3]['right'] == 'Файлдың атын ауыстырдым'


def test_rotation_and_explicit_disabled(monkeypatch):
    day = dt.date(2026, 12, 22)
    days = [day + dt.timedelta(days=i) for i in range(4)]
    for name in editor.VOICES:
        assert sorted(editor.visual_day(name,d,True,True) for d in days) == ['carousel','carousel','meme','review']
    monkeypatch.setenv('AUTO_MEME','0')
    assert all(editor.visual_day('demo',d,False,False)=='photo' for d in days)


def setup_plan(monkeypatch):
    monkeypatch.setenv('OPENAI_CONTENT_ACCOUNTS','demo')
    monkeypatch.setenv('PUBLIC_URL','https://example.org')
    monkeypatch.setenv('POSTS_PER_DAY','6')
    monkeypatch.setenv("MAX_POSTS_PER_DAY", "5")
    monkeypatch.setenv('SMART_TIMES','0')
    monkeypatch.setattr(bot,'ACCOUNT','demo')
    monkeypatch.setattr(bot,'MY_USERNAME','demo')
    monkeypatch.setattr(bot,'PROFILE',{})
    monkeypatch.setattr(bot,'is_biz',lambda:True)
    monkeypatch.setattr(bot,'kv_get',lambda *a:None)
    monkeypatch.setattr(bot,'rubric_for',lambda day:None)
    monkeypatch.setattr(bot.accounts,'configured_accounts',lambda:[])
    monkeypatch.setattr(bot.portfolio_studio,'has_approved_reviews',lambda account:True,raising=False)
    monkeypatch.setattr(bot.es.campaigns,'should_publish_promo_slot',lambda *a,**kw: False)


def test_full_plan_uses_visual_slot_once(monkeypatch):
    setup_plan(monkeypatch)
    observed=[]
    for i in range(4):
        now = dt.datetime(2026,12,22+i,tzinfo=bot.ALMATY)
        plan = bot.biz_day_plan(now)
        roles=list(plan['roles'].values()) + (['carousel'] if plan['carousel'] else [])
        assert len(roles)<=5
        visuals=[r for r in roles if r in ('meme','review','photo','carousel')]
        assert len(visuals)==1
        observed.extend(visuals)
        assert not bot.carousel_due(now,slot_ts=None)
        assert not bot.carousel_missed(now,slot_ts=None)
    assert sorted(observed)==['carousel','carousel','meme','review']


def test_approval_blocks_carousel(monkeypatch):
    setup_plan(monkeypatch)
    monkeypatch.setenv('POST_APPROVAL_MODE','1')
    assert not bot.carousel_due(slot_ts=123)
    for i in range(4):
        assert not bot.biz_day_plan(dt.datetime(2026,12,22+i,tzinfo=bot.ALMATY))['carousel']


def test_meme_no_duplicate_or_plain_fallback(monkeypatch):
    setup_plan(monkeypatch)
    monkeypatch.setattr(bot,'photo_posted_today',lambda:False)
    monkeypatch.setattr(bot,'make_card',lambda *a,**kw:'abc123')
    sent=Mock(side_effect=bot.PublishUncertain('timeout'))
    monkeypatch.setattr(bot,'publish_image',sent)
    text=Mock()
    monkeypatch.setattr(bot,'publish',text)
    import pytest
    with pytest.raises(bot.PublishUncertain):
        bot._publish_ready_post('Күту: Ұйқы\nШындық: Диплом',role='meme',meta={'tag':'универ'})
    sent.assert_called_once()
    text.assert_not_called()


def test_activity_no_private_text_or_writes(tmp_path):
    now=20000000
    assert healthcheck.activity_20d(tmp_path, 'demo', now)['error']=='missing_database'
    path=tmp_path/'agent_demo.db'
    with sqlite3.connect(path) as c:
        c.executescript('''CREATE TABLE posts(ts INTEGER); INSERT INTO posts VALUES(1),(19999995),(19999999);
        CREATE TABLE events(ts INTEGER,kind TEXT,level TEXT,msg TEXT); INSERT INTO events VALUES(19999998,'limit','warn','private');
        CREATE TABLE kv(k TEXT,v TEXT); INSERT INTO kv VALUES('post_approval_mode','1');''')
    c.close()
    stamp=path.stat().st_mtime_ns
    result=healthcheck.activity_20d(tmp_path,'demo',now)
    assert result['posts']==2 and result['days_with_posts']==1 and result['approval_required']
    assert result['warnings_and_errors']=={'limit':1} and 'private' not in str(result)
    assert stamp==path.stat().st_mtime_ns


def test_generated_meme_passes_editor_and_preserves_role(monkeypatch):
    setup_plan(monkeypatch)
    monkeypatch.setattr(bot,'IS_TEACHER',False)
    monkeypatch.setattr(bot,'load_state',lambda:{'posts':[]})
    monkeypatch.setattr(bot,'save_state',Mock())
    monkeypatch.setattr(bot,'LAST_META',{})
    monkeypatch.setattr(bot,'LAST_KIND',{})
    monkeypatch.setattr(bot,'format_brief',lambda kind:'Әзіл')
    monkeypatch.setattr(bot,'knowledge_block',lambda *a,**kw:'')
    monkeypatch.setattr(bot,'fewshot_block',lambda *a:'')
    monkeypatch.setattr(bot,'post_feedback_block',lambda:'')
    monkeypatch.setattr(bot,'hot_tags',lambda n:['диплом'])
    monkeypatch.setattr(bot,'reviewed',lambda text,ctx:text)
    monkeypatch.setattr(bot,'claude_budget_status',lambda:{'mode':'normal'})
    monkeypatch.setattr(bot,'_allowed_prices',lambda:set())
    monkeypatch.setattr(bot,'_market_samples',lambda:['Диплом тақырыбы қалай?','Қорғау қашан?'])
    caption='Күту: Бүгін дипломды бітірем\nШындық: Файлдың атын ауыстырдым'
    drafts=Mock(return_value=[caption+'\nTAG: диплом'])
    monkeypatch.setattr(bot,'_gen_drafts',drafts)
    critic=Mock(return_value={'ok':True,'score':9})
    monkeypatch.setattr(bot.critic_agent,'evaluate_draft',critic)
    assert bot.make_post_biz('meme') == caption
    assert bot.LAST_META['role']=='meme'
    assert 'нақты сұрақ' in drafts.call_args.args[0][0]
    critic.assert_called_once()


def test_meme_critic_scores_humor_instead_of_sales():
    caption='Күту: Бүгін дипломды бітірем\nШындық: Файлдың атын ауыстырдым'
    evaluate=Mock(return_value='{"score":9,"ok":true}')
    result=bot.critic_agent.evaluate_draft(caption,account='demo',role='meme',claude_fn=evaluate)
    assert result['ok'] and not result['skipped']
    prompt=evaluate.call_args.args[1]
    assert 'Әзіл түсінікті' in prompt and 'Пайда/сату' not in prompt
    assert editor.problems(caption+' https://example.org', [], 'meme')
