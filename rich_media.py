"""Owner-reviewed Threads payloads. No media fetching or file hosting here."""
import ipaddress
import json
import os
import re
import signal
import sys
import time
from dataclasses import dataclass
from urllib.parse import urlsplit


def enabled():
    return os.environ.get('RICH_MEDIA_ENABLED') == '1'


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '[OWNER]' in value:
        raise ValueError('invalid text')
    value.encode('utf-8')


def _item(item):
    if not isinstance(item, dict) or set(item) - {'type', 'url', 'alt_text'}:
        raise ValueError('invalid media')
    kind = item.get('type')
    if kind not in ('image', 'video'):
        raise ValueError('invalid media type')
    url = item.get('url')
    _text(url, 2048)
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or parsed.username is not None or parsed.fragment
            or parsed.port not in (None, 443) or re.search(r'[\s\\\x00-\x1f]', url)
            or '.' not in host or host.endswith(('.local', '.localhost', '.internal', '.'))):
        raise ValueError('expected a public HTTPS URL')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r'[a-z0-9.-]+\.(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})', host):
            raise ValueError('invalid hostname')
        host.encode('ascii').decode('idna')
    else:
        if not ip.is_global:
            raise ValueError('non-public address')
    fields = {'media_type': kind.upper(), kind + '_url': url}
    if 'alt_text' in item:
        _text(item['alt_text'], 1000)
        fields['alt_text'] = item['alt_text']
    return fields


def parse(raw):
    """Return caption, Graph item parameters and optional TEXT attachment."""
    obj = json.loads(raw)
    if not isinstance(obj, dict) or set(obj) not in ({'text', 'items'}, {'text', 'gif_id'}, {'text', 'attachment'}):
        raise ValueError('expected one format')
    text = obj['text']
    _text(text, 500)
    if 'items' in obj:
        items = obj['items']
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            raise ValueError('expected 1–20 items')
        return text, [_item(item) for item in items], {}
    if 'gif_id' in obj:
        gif = obj['gif_id']
        if not isinstance(gif, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', gif):
            raise ValueError('invalid GIPHY id')
        return text, [], {'gif_attachment': {'gif_id': gif, 'provider': 'GIPHY'}}
    _text(obj['attachment'], 10000)
    return text, [], {'text_attachment': {'plaintext': obj['attachment']}}


@dataclass(frozen=True)
class Approved:
    account: str
    payload: str


def worker():
    # A fresh process uses bot's normal --account state, token and ledger.
    import bot
    approved = Approved(**json.load(sys.stdin))
    text, items, attachment = parse(approved.payload)
    if items:
        kind = 'carousel' if len(items) > 1 else items[0]['media_type'].lower()
    else:
        kind = 'gif' if 'gif_attachment' in attachment else 'attachment'
    try:
        pid = bot.publish(text, rich=approved)
    except bot.PublishSkipped:
        return 'DRY_RUN: жіберілмеді'
    except bot.PublishLimited:
        return 'Жариялау лимиті: жіберілмеді'
    except bot.PublishRejected:
        return 'Threads жариялаудан бас тартты: жіберілмеді'
    except bot.PublishBlocked:
        return 'Тексерістен өтпеді: жіберілмеді'
    except bot.PublishUncertain:
        return 'Нәтиже белгісіз. Қайталаудан бұрын Threads-ті тексеріңіз.'
    except Exception:
        return 'Материалды дайындау қатесі: жіберілмеді'
    bot.db_exec('INSERT INTO posts(id, ts, kind, topic, text) VALUES(?,?,?,?,?)',
                (pid, int(time.time()), 'rich:' + kind, '', text))
    return f'Жарияланды: {pid}'


if __name__ == '__main__':
    # Keep Approved's class identity identical to the one imported by bot.
    import rich_media
    # Dedicated Linux process: bound all uploads, retries and waits together,
    # leaving five minutes for cleanup before admin's outer 1200s timeout.
    def deadline(signum, frame):
        raise TimeoutError('rich worker deadline')

    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(900)
    print(json.dumps({'result': rich_media.worker()}))
