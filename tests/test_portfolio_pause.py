from unittest.mock import Mock

import pytest
import bot
import portfolio_studio as ps


@pytest.mark.parametrize('account', ['studentswork.kz','esse.slaid.kz','pedagog_mektebi'])
def test_work_carousel_manual_only(monkeypatch, account):
    monkeypatch.setattr(bot,'ACCOUNT',account)
    monkeypatch.setenv('PORTFOLIO_CAROUSEL_RATIO','1')
    monkeypatch.delenv('AUTO_PORTFOLIO_WORKS',raising=False)
    monkeypatch.setattr(ps,'has_portfolio_assets',lambda:True)
    auto=Mock(return_value={'spec':{},'paths':[]})
    auto.__module__='bot'
    manual=Mock(return_value={'spec':{},'paths':[]})
    monkeypatch.setattr(bot,'make_carousel_biz',auto)
    monkeypatch.setattr(bot,'make_portfolio_carousel_biz',manual)
    bot.cmd_carousel(dry=True)
    manual.assert_not_called()
    auto.assert_called_once()
    bot.cmd_carousel(dry=True,portfolio=True)
    manual.assert_called_once()


def test_review_eligibility_and_no_cross_profile_fallback(monkeypatch,tmp_path):
    monkeypatch.setattr(ps,'ASSETS_DIR',tmp_path)
    root=tmp_path/'reviews'
    root.mkdir()
    (root/'ok.jpg').touch()
    (tmp_path/'work.jpg').touch()
    monkeypatch.setattr(ps,'load_manifest',lambda:{'reviews':[
        dict(id='ok',file='reviews/ok.jpg',accounts=['esse']),
        dict(id='work',file='work.jpg',accounts=['esse']),
        dict(id='other',file='reviews/ok.jpg',accounts=['pedagog'])]})
    assert not ps.has_approved_reviews('esse.slaid.kz')
    monkeypatch.setenv('APPROVED_REVIEWS_ESSE','ok,work,other')
    monkeypatch.setenv('APPROVED_REVIEWS_STUDENTSWORK','ok')
    assert not ps.has_approved_reviews('studentswork.kz')
    assert not ps.has_approved_reviews('other')
    assert ps.has_approved_reviews('esse.slaid.kz')
    render=Mock()
    monkeypatch.setattr(ps,'render_reviews_4',render)
    image, refs=ps.render_approved_reviews('esse.slaid.kz',tmp_path,[])
    assert image and refs==['ok'] and render.call_args.args[2]==[root/'ok.jpg']
    monkeypatch.setenv('SERVICE_PORTFOLIO_PHOTO','0')
    assert not ps.has_approved_reviews('esse.slaid.kz')


def test_uncertain_carousel_not_republished_as_text(monkeypatch):
    monkeypatch.setattr(bot,'ACCOUNT','demo')
    monkeypatch.setenv('OPENAI_CONTENT_ACCOUNTS','demo')
    monkeypatch.setattr(bot,'publish_limit_reason',lambda *_:None)
    monkeypatch.setattr(bot,'kv_get',lambda *_:0)
    store=Mock()
    monkeypatch.setattr(bot,'kv_set',store)
    monkeypatch.setattr(bot,'make_carousel_biz',Mock(return_value={'spec':{'post_text':'A practical lesson for the class','tag':'education'},'ids':['a','b']}))
    monkeypatch.setattr(bot,'publish_carousel',Mock(side_effect=bot.PublishUncertain('timeout')))
    monkeypatch.setattr(bot,'publish',Mock())
    with pytest.raises(bot.PublishUncertain):
        bot.cmd_carousel(portfolio=False)
    assert store.call_args.args[1]==2
    bot.publish.assert_not_called()
