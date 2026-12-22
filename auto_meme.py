"""Owner rule (Nov 2026): the agent itself posts client-bringing meme posts, no manual step.

- Every day one daytime slot of the business plan becomes role "meme": the agent writes a
  client-bringing meme post (owner-style drafts + judge + rules), draws the meme card and publishes it.
- Telegram /post publishes right away (no confirm button). Set OWNER_POST_CONFIRM=1 to bring the button back.
- AUTO_MEME=0 turns the daily meme slot off; AUTO_MEME_ASK (env) or profile "auto_meme_ask" changes its brief.
"""
import datetime
import os

AUTO_MEME_ASK = ("мем, клиент әкелетін, ең жоғары деңгейде: студент өзін бірден танитын күлкілі жағдай "
                 "(жетекші, дедлайн, курстық, диплом, сессия, антиплагиат), соңы біздің қызметке жұмсақ байлансын, "
                 "оқырман досына жіберсін, ал керек адам WhatsApp-қа жазсын")


def install_bot(bot):
    from openai_provider import enabled as openai_enabled
    if openai_enabled(bot.ACCOUNT):
        return  # native account rotation instead of the legacy trend wrapper

    def enabled():
        return os.environ.get("AUTO_MEME", "0") == "1" and bool(
            bot.PROFILE.get("auto_meme_ask") or bot.ACCOUNT.startswith("studentswork"))

    def meme_ask():
        return (os.environ.get("AUTO_MEME_ASK") or bot.PROFILE.get("auto_meme_ask") or AUTO_MEME_ASK).strip()

    orig_plan = bot.biz_day_plan

    def biz_day_plan(now):
        plan = orig_plan(now)
        if not enabled():
            return plan
        roles = plan.setdefault("roles", {})
        try:
            hw = bot.hour_weights() if os.environ.get("SMART_TIMES", "1") == "1" else {}
        except Exception:
            hw = {}
        hour_of = lambda t: datetime.datetime.fromtimestamp(t, bot.ALMATY).hour
        cands = [t for t in plan.get("slots", []) if roles.get(str(t)) == "trend" and 12 <= hour_of(t) <= 22] or \
                [t for t in plan.get("slots", []) if roles.get(str(t)) == "trend"]
        cands = [t for t in cands if roles.get(str(t)) not in ("promo", "service")]
        if cands:
            best = max(cands, key=lambda t: (hw.get(hour_of(t), 0.5) if hw else 0.5, -abs(hour_of(t) - 19)))
            roles[str(best)] = "meme"
        return plan

    orig_make = bot.make_post_biz

    def make_post_biz(role=None):
        if role == "meme":
            bot.OWNER_ASK["v"] = meme_ask()
            return orig_make("owner")
        return orig_make(role)

    orig_want = bot.want_image

    def want_image(kind=""):
        if bot.LAST_META.get("role") == "meme" and bot.is_biz() and bot.public_base() and not getattr(bot, "photo_posted_today", lambda: False)():
            return True
        return orig_want(kind)

    bot.biz_day_plan = biz_day_plan
    bot.make_post_biz = make_post_biz
    bot.want_image = want_image


def install_admin(admin):
    orig_job = admin._owner_draft_job

    def _owner_draft_job(tok, chat_id, msg_id, acct, key):
        if os.environ.get("OWNER_POST_CONFIRM", "0") == "1":
            return orig_job(tok, chat_id, msg_id, acct, key)
        item = admin._TG_CACHE.get(key) or {}
        res = admin._run_bot_json(acct, ["owner_draft", "--ask", item.get("ask") or ""], timeout=420)
        admin._tg_api(tok, "deleteMessage", {"chat_id": chat_id, "message_id": msg_id})
        if not res.get("ok"):
            admin._tg_api(tok, "sendMessage", {"chat_id": chat_id, "text": f"⚠️ Агент жаза алмады: {res.get('error')}"})
            return
        item.update(acct=acct, text=res.get("text") or "", kind=res.get("kind") or "", tag=res.get("tag") or "",
                    img_id=res.get("img_id") or "")
        admin._TG_CACHE[key] = item
        if res.get("img_url"):
            admin._tg_api(tok, "sendPhoto", {"chat_id": chat_id, "photo": res["img_url"]}, timeout=40)
        admin._tg_api(tok, "sendMessage", {"chat_id": chat_id, "disable_web_page_preview": True,
                                           "text": f"✍️ @{acct} агенті өзі жазды, жариялап жатыр:\n\n{res.get('text')}"[:3900]})
        admin._owner_publish_job(tok, chat_id, acct, key)

    admin._owner_draft_job = _owner_draft_job
