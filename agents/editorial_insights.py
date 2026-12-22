"""Account-local editorial decisions. Never fetch or reproduce competitor copy."""
import os
import re
import random
import statistics
from collections import Counter, defaultdict

DAY = 86400


def enabled(account):
    return bool(account) and account in {s.strip() for s in os.getenv('EDITORIAL_PILOT_ACCOUNTS', '').split(',')}


def niche_signals(rows, account, pains):
    # Only return phrases from the account's own seasonal calendar. One vote
    # per author and topic prevents prolific accounts from dominating a niche.
    authors = defaultdict(set)
    for user, text in rows:
        user = (user or '').lstrip('@').casefold()
        if not user or user == account.casefold():
            continue
        words = set(re.findall(r'\w{4,}', (text or '').casefold()))
        for pain in pains:
            if words.intersection(re.findall(r'\w{4,}', pain.casefold())):
                authors[pain].add(user)
    return {p: len(users) for p, users in authors.items() if len(users) >= 2}


def performance(rows):
    """Compare mature posts, not impressions or clicks as a proxy for orders."""
    groups = defaultdict(list)
    for kind, views, replies, reposts, quotes, rating in rows:
        if kind and views and views > 0:
            groups[kind].append((1000 * sum(v or 0 for v in (replies, reposts, quotes)) / views, rating))
    result = {}
    for kind, samples in groups.items():
        ratings = Counter(r for _, r in samples if r is not None)
        result[kind] = {
            'posts': len(samples), 'lead_posts': sum(n for r, n in ratings.items() if r >= 2),
            'negative': sum(n for r, n in ratings.items() if r < 0),
            'median_actions_per_1000': round(statistics.median(x for x, _ in samples), 2),
        }
    return result


def record_outcome(conn, account, post_id, reference, stage):
    """One opaque enquiry reference per account. A payment includes a lead."""
    if not enabled(account):
        raise PermissionError('Editorial pilot disabled')
    if stage not in ('lead', 'paid') or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', reference):
        raise ValueError('Expected an opaque reference and lead or paid')
    with conn:
        if not conn.execute('SELECT 1 FROM posts WHERE id=? AND deleted=0', (post_id,)).fetchone():
            raise ValueError('Unknown post')
        changed = conn.execute('''INSERT INTO editorial_outcomes(reference,post_id,paid) VALUES(?,?,?)
            ON CONFLICT(reference) DO UPDATE SET paid=MAX(paid,excluded.paid)
            WHERE post_id=excluded.post_id''', (reference, post_id, int(stage == 'paid'))).rowcount
        if not changed:
            raise ValueError('Reference already attributed to another post')


def report(db_rows, account, pains, now):
    if not enabled(account):
        return {'enabled': False}
    market = db_rows('SELECT username, text FROM market_posts WHERE ts>=? ORDER BY ts DESC LIMIT 500',
                     (now - 7 * DAY,))
    history = db_rows('''SELECT p.kind,p.views,p.replies,p.reposts,p.quotes,f.rating
        FROM posts p LEFT JOIN post_feedback f ON p.id=f.post_id
        WHERE p.deleted=0 AND p.ts BETWEEN ? AND ? AND p.stats_ts>=p.ts+?
        ORDER BY p.ts DESC LIMIT 500''', (now - 29 * DAY, now - DAY, DAY))
    outcomes = db_rows('''SELECT p.kind, COUNT(*), SUM(o.paid) FROM editorial_outcomes o
        JOIN (SELECT id,kind,views FROM posts WHERE deleted=0 AND ts BETWEEN ? AND ?
              AND stats_ts>=ts+? ORDER BY ts DESC LIMIT 500) p ON p.id=o.post_id
        WHERE p.views>0 GROUP BY p.kind''', (now - 29 * DAY, now - DAY, DAY))
    formats = performance(history)
    for kind, leads, paid in outcomes:
        if kind in formats:
            formats[kind].update(leads=leads, paid=paid)
    return {'enabled': True, 'account': account, 'niche_authors': niche_signals(market, account, pains),
            'formats': formats}


def choose(summary, candidates, pains, recent, recent_topics=()):
    """Only choose a useful format from the account's shortlist. No paid/owner slots."""
    available = [k for k in candidates if k not in recent[-2:]] or list(candidates)
    stats = summary['formats']
    eligible = [k for k in available if stats.get(k, {}).get('posts', 0) >= 3]
    if len(eligible) >= 2:
        def rank(k):
            row = stats[k]
            return (row.get('paid', 0) / row['posts'], row.get('leads', 0) / row['posts'],
                    (row['lead_posts'] - row['negative']) / row['posts'], row['median_actions_per_1000'])
        kind = max(eligible, key=rank)
    else:
        kind = min(available, key=lambda k: stats.get(k, {}).get('posts', 0))
    topics = [p for p in pains if p not in recent_topics] or pains
    votes = summary['niche_authors']
    best = max(votes.get(p, 0) for p in topics)
    return kind, random.choice([p for p in topics if votes.get(p, 0) == best])
