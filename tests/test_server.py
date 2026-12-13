"""Tests for server.py on fake account folders (TASK-653). py -3 F:/development/hub/tests/test_server.py"""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402

NOW = datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc)
fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def folder(root, name, login, five_used=None, week_used=None, week_reset=None, seen=NOW):
    f = root / name
    f.mkdir()
    if login:
        (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': login}}), encoding='utf-8')
    if five_used is not None:
        rl = {'five_hour': {'used_percentage': five_used, 'resets_at': (NOW + timedelta(hours=2)).timestamp()},
              'seven_day': {'used_percentage': week_used, 'resets_at': (week_reset or NOW + timedelta(days=4)).timestamp()}}
        (f / 'usage-latest.json').write_text(json.dumps({'at': seen.isoformat(), 'rate_limits': rl}), encoding='utf-8')
    return str(f)


with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    slots = [
        {'id': 'ok', 'folder': folder(root, 'ok', 'a@x', 30, 50), 'email': 'a@x', 'plan_ends': '2027-01-30'},
        {'id': 'swapped', 'folder': folder(root, 'swapped', 'b@x', 10, 10), 'email': 'a@x', 'plan_ends': None},
        {'id': 'nologin', 'folder': folder(root, 'nologin', None), 'email': 'c@x', 'plan_ends': None},
        {'id': 'planend', 'folder': folder(root, 'planend', 'd@x', 0, 20), 'email': 'd@x', 'plan_ends': '2026-12-05'},
        {'id': 'weekend', 'folder': folder(root, 'weekend', 'e@x', 0, 40, NOW + timedelta(hours=10)), 'email': 'e@x',
         'plan_ends': None},
        {'id': 'stale', 'folder': folder(root, 'stale', 'f@x', 0, 0, seen=NOW - timedelta(hours=9)), 'email': 'f@x',
         'plan_ends': None},
        {'id': 'missing', 'folder': str(root / 'nothere'), 'email': 'g@x', 'plan_ends': None},
    ]
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    s = {x['id']: x for x in server.status(NOW, reg)['slots']}

    check('ok slot: login ok, no alarm, no burn', s['ok']['login_state'] == 'ok' and not s['ok']['alarms']
          and not s['ok']['burn'], s['ok'])
    check('ok slot: 5h left 70, week left 50', s['ok']['five']['left'] == 70 and s['ok']['week']['left'] == 50, s['ok'])
    check('ok slot: plan days left 59', s['ok']['plan_days_left'] == 59, s['ok']['plan_days_left'])
    check('swapped login: WRONG LOGIN alarm', s['swapped']['login_state'] == 'WRONG LOGIN'
          and any('WRONG LOGIN' in a for a in s['swapped']['alarms']), s['swapped'])
    check('no login: not logged in', s['nologin']['login_state'] == 'not logged in', s['nologin'])
    check('plan ends in 3 days with 80% left: burn', any('plan ends in 3 days' in b for b in s['planend']['burn']),
          s['planend']['burn'])
    check('week resets in 10 h with 60% unused: burn', any('week resets in 10 h' in b for b in s['weekend']['burn']),
          s['weekend']['burn'])
    check('9 h old numbers: stale', s['stale']['stale'] and not s['ok']['stale'], (s['stale']['stale'], s['ok']['stale']))
    check('missing folder: alarm, no crash', s['missing']['login_state'] == 'no folder' and s['missing']['alarms'],
          s['missing'])

# owner 5 Dec 2026: a tab on the everyday ~/.claude (no slot) still has a planet: that of the slot with the same login
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    slots = [{'id': 'one', 'folder': folder(root, 'one', 'a@x'), 'email': 'a@x'},
             {'id': 'two', 'folder': folder(root, 'two', 'b@x'), 'email': 'b@x'}]
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    got = server.status(NOW, reg, Path(folder(root, 'everyday', 'B@x'))).get('everyday')
    check('everyday login: named as the slot with the same login', got == 'two', got)
    got = server.status(NOW, reg, Path(folder(root, 'other', 'z@x'))).get('everyday', 'no field')
    check('everyday login of no slot: none', got is None, got)

# --- TASK-653 owner items 1-4 + burn next step (2 Dec 2026). Each check name starts with its item. ---
WEEK_BACK = NOW + timedelta(days=8)          # 10 Dec 08:00 UTC
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    slots = [
        # item 1: 5h full, week empty -> usable 0, grey, next chance = the week reset
        {'id': 'dryweek', 'folder': folder(root, 'dryweek', 'a@x', 0, 100, WEEK_BACK), 'email': 'a@x', 'plan_ends': '2027-02-01'},
        {'id': 'ok', 'folder': folder(root, 'ok', 'b@x', 30, 50), 'email': 'b@x', 'plan_ends': '2027-01-30'},
        # item 2: week resets 6 Dec, plan ends 9 Dec -> one more window; week resets 6 Dec, plan ends 5 Dec -> none
        {'id': 'onemore', 'folder': folder(root, 'onemore', 'c@x', 20, 40), 'email': 'c@x', 'plan_ends': '2026-12-09'},
        {'id': 'nomore', 'folder': folder(root, 'nomore', 'd@x', 20, 40), 'email': 'd@x', 'plan_ends': '2026-12-05'},
        # item 3: week empty, plan ends 8 Dec, week back 10 Dec -> do not renew; plan after the reset -> no such advice
        {'id': 'renewbad', 'folder': folder(root, 'renewbad', 'e@x', 0, 100, WEEK_BACK), 'email': 'e@x', 'plan_ends': '2026-12-08'},
    ]
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    s = {x['id']: x for x in server.status(NOW, reg)['slots']}
    d, o = s['dryweek'], s['ok']
    check('[grey] week 0 + 5h 100: usable 0 and grey', d.get('usable') == 0 and d.get('grey') is True, d)
    check('[grey] next chance is the week reset', d.get('next_chance') == WEEK_BACK.isoformat(), d.get('next_chance'))
    check('[grey] a usable slot: usable = min(5h, week) = 50, not grey', o.get('usable') == 50 and o.get('grey') is False, o)
    lc1, lc0 = s['onemore'].get('last_chance') or {}, s['nomore'].get('last_chance') or {}
    check('[lastchance] week resets before the plan ends: one more window',
          lc1.get('week_resets') == 1 and 'one more window' in (lc1.get('text') or ''), lc1)
    check('[lastchance] no reset before the plan ends: what is left now is all',
          lc0.get('week_resets') == 0 and 'what is left now is all' in (lc0.get('text') or ''), lc0)
    check('[lastchance] the 5h reset (in 2 h) comes before both plan ends',
          lc1.get('five_before_end') is True and lc0.get('five_before_end') is True, (lc1, lc0))
    check('[lastchance] a slot with a far plan end gets none', not s['ok'].get('last_chance'), s['ok'].get('last_chance'))
    adv = s['renewbad'].get('advice') or ''
    check('[renew] dry week, plan ends before the week is back: do not renew, start a new account',
          'do not renew' in adv and 'start a new account' in adv and '8 Dec' in adv and '10 Dec' in adv, adv)
    check('[renew] dry week but the plan runs past the reset: no renew advice', not d.get('advice'), d.get('advice'))

# item 4: fresh goes before a clean (used, timers full) slot even when the clean one's plan runs longer
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    slots = [
        {'id': 'cleanlong', 'folder': folder(root, 'cleanlong', 'a@x', 0, 0), 'email': 'a@x', 'plan_ends': '2027-03-01'},
        {'id': 'freshshort', 'folder': folder(root, 'freshshort', 'b@x'), 'email': 'b@x', 'plan_ends': '2027-01-02'},
    ]
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    st = server.status(NOW, reg)
    sx = {x['id']: x for x in st['slots']}
    check('[pool] a clean used slot with a longer plan: the fresh one is still picked first',
          sx['cleanlong'].get('clean') is True and ((st.get('pool') or {}).get('pick') or {}).get('id') == 'freshshort',
          (sx['cleanlong'].get('clean'), st.get('pool')))

# item 4: six slots in the rotation pool; BURN names the clean account to start next
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    slots = [
        {'id': 'act1', 'folder': folder(root, 'act1', 'a@x', 30, 40), 'email': 'a@x', 'plan_ends': '2027-01-20'},
        {'id': 'act2', 'folder': folder(root, 'act2', 'b@x', 10, 20), 'email': 'b@x', 'plan_ends': '2027-01-10'},
        # renewed, plan runs longest, but the week is empty: must never be the pick
        {'id': 'renewed', 'folder': folder(root, 'renewed', 'c@x', 0, 100, WEEK_BACK), 'email': 'c@x', 'plan_ends': '2027-02-28'},
        {'id': 'ending', 'folder': folder(root, 'ending', 'd@x', 0, 50), 'email': 'd@x', 'plan_ends': '2026-12-06'},
        {'id': 'lapsed', 'folder': folder(root, 'lapsed', 'e@x', 0, 0), 'email': 'e@x', 'plan_ends': '2026-11-30'},
        {'id': 'fresh', 'folder': folder(root, 'fresh', 'f@x'), 'email': 'f@x', 'plan_ends': '2027-01-02'},
    ]
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    st = server.status(NOW, reg)
    s = {x['id']: x for x in st['slots']}
    pool = st.get('pool') or {}
    states = {k: v.get('state') for k, v in s.items()}
    check('[pool] states: active, cooling, ending, lapsed, fresh',
          states == {'act1': 'active', 'act2': 'active', 'renewed': 'cooling', 'ending': 'ending', 'lapsed': 'lapsed',
                     'fresh': 'fresh'}, states)
    check('[pool] cooling says when it is back (the week reset)', s['renewed'].get('back_at') == WEEK_BACK.isoformat(),
          s['renewed'].get('back_at'))
    check('[pool] next pick is the fresh full slot, not the renewed one with an empty week',
          (pool.get('pick') or {}).get('id') == 'fresh', pool.get('pick'))
    check('[pool] swap out the ending slot, when its plan ends',
          (pool.get('swap_out') or {}).get('id') == 'ending' and '6 Dec' in ((pool.get('swap_out') or {}).get('when') or ''),
          pool.get('swap_out'))
    check('[pool] counts the ones in use against the target of 3 (the fresh pick is not counted)',
          pool.get('in_use') == 3 and pool.get('target') == 3, pool)
    bn = s['ending'].get('burn_next') or {}
    check('[burnnext] the burn flag names the clean account to start next', s['ending']['burn'] and bn.get('to') == 'fresh'
          and 'then switch to' in (bn.get('text') or ''), bn)
    check('[burnnext] 4 days left: burn steadily, not an alarm', bn.get('urgency') == 'steady' and not s['ending']['alarms'], bn)
    check('[burnnext] a slot without burn has no next step', not s['act1'].get('burn_next'), s['act1'].get('burn_next'))
    # no clean slot left: the burn still says so plainly
    slots = [x for x in slots if x['id'] not in ('fresh',)]
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    st = server.status(NOW, reg)
    bn = next(x for x in st['slots'] if x['id'] == 'ending').get('burn_next') or {}
    check('[pool] no clean slot: no pick, and the burn says a new account is needed',
          (st.get('pool') or {}).get('pick') is None and bn.get('to') is None and 'no clean account' in (bn.get('text') or ''), (st.get('pool'), bn))

SAMPLE = """# To-do: x

intro line

## Now
- [ ] one
- [x] two done
stray text
## Soon
- [ ] three
## Someday

## Done
"""
td = server.parse_todo(SAMPLE)
check('todo: four parts in order', [p['name'] for p in td['parts']] == ['Now', 'Soon', 'Someday', 'Done'], td)
check('todo: head keeps title and intro', td['head'].startswith('# To-do: x') and 'intro line' in td['head'], td['head'])
check('todo: items text and done flag', [(i['text'], i['done']) for i in td['parts'][0]['items']]
      == [('one', False), ('two done', True)], td['parts'][0])
check('todo: unknown line kept in its part', td['parts'][0]['other'] == ['stray text'], td['parts'][0])
check('todo: empty parts have no items', not td['parts'][2]['items'] and not td['parts'][3]['items'], td)
check('todo: missing file is four empty parts', [p['name'] for p in server.read_todo(Path('nothere.md'))['parts']]
      == ['Now', 'Soon', 'Someday', 'Done'])

# --- writing (TASK-654 job 002): TODO.md is the owner's file, a write must lose nothing ---
import select
import shutil
import socket
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

real = Path(server.__file__).resolve().parent / 'TODO.md'
# No TODO.md in a fresh checkout (TASK-662): fall back to a file written in the canonical form render_todo writes,
# typed out here so a change to render_todo still fails this check. SAMPLE is not canonical (stray line, missing
# blank lines), so it cannot stand in.
CANONICAL = ('# To-do: x\n\nintro line\n\n## Now\n- [ ] one\n- [x] two done\nstray text\n\n## Soon\n- [ ] three\n\n'
             '## Someday\n\n## Done\n')
real_text = real.read_text(encoding='utf-8') if real.is_file() else CANONICAL
check("write: round trip of today's TODO.md", server.render_todo(server.parse_todo(real_text)) == real_text,
      server.render_todo(server.parse_todo(real_text)))
check('write: round trip of the sample (stray line, empty parts)',
      server.parse_todo(server.render_todo(server.parse_todo(SAMPLE))) == server.parse_todo(SAMPLE))
odd = '# T\n\nintro\n\n## Now\n- [ ] a\n\n## Extra\n- [x] z\nnote\n'
check('write: unknown part and its lines survive', 'note' in server.render_todo(server.parse_todo(odd))
      and '## Extra' in server.render_todo(server.parse_todo(odd)))

tmp = Path(tempfile.mkdtemp())
tf = tmp / 'TODO.md'
tf.write_text(SAMPLE, encoding='utf-8')


def items(part, path=tf):
    return [(i['text'], i['done']) for i in next(p for p in server.read_todo(path)['parts'] if p['name'] == part)['items']]


server.todo_action(tf, {'op': 'add', 'part': 'Soon', 'text': 'new thing'})
check('write: add puts the item at the top of the part, a fresh read shows it',
      items('Soon') == [('new thing', False), ('three', False)], items('Soon'))
server.todo_action(tf, {'op': 'tick', 'part': 'Now', 'index': 0})
check('write: tick', items('Now') == [('one', True), ('two done', True)], items('Now'))
server.todo_action(tf, {'op': 'tick', 'part': 'Now', 'index': 0})
check('write: untick', items('Now') == [('one', False), ('two done', True)], items('Now'))
server.todo_action(tf, {'op': 'move', 'part': 'Now', 'index': 1, 'to': 'Done'})
check('write: move to another part, tick state kept', items('Done') == [('two done', True)] and items('Now') == [('one', False)],
      (items('Now'), items('Done')))
after = tf.read_text(encoding='utf-8')
check('write: head, stray line and other items kept', after.startswith('# To-do: x\n\nintro line\n') and 'stray text' in after
      and '- [ ] three' in after, after)
for bad in ({'op': 'tick', 'part': 'Now', 'index': 9}, {'op': 'move', 'part': 'Now', 'index': 0, 'to': 'Nowhere'},
            {'op': 'add', 'part': 'Now', 'text': '  '}, {'op': 'zap'}, {'op': 'add', 'part': 'Nope', 'text': 'x'},
            {'op': 'add', 'part': 'Now', 'text': 'two\nlines'}):
    before = tf.read_text(encoding='utf-8')
    try:
        server.todo_action(tf, bad)
        ok = False
    except ValueError:
        ok = tf.read_text(encoding='utf-8') == before
    check(f'write: refused and file untouched: {bad}', ok)

# the HTTP route, a test server on a free port against a temp TODO.md
http_file = tmp / 'http-TODO.md'
shutil.copy(tf, http_file)
server.TODO = http_file
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}/api/todo'


def post(body):
    req = urllib.request.Request(base, data=json.dumps(body).encode('utf-8'), method='POST',
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def get():
    with urllib.request.urlopen(base) as r:
        return json.loads(r.read())


def names(d, part):
    return [(i['text'], i['done']) for i in next(p for p in d['parts'] if p['name'] == part)['items']]


code, answer = post({'op': 'add', 'part': 'Now', 'text': 'via http'})
check('http: add answers 200 with the new list', code == 200 and names(answer, 'Now')[0] == ('via http', False), (code, answer))
check('http: GET /api/todo shows it (reload keeps it)', names(get(), 'Now')[0] == ('via http', False))
post({'op': 'tick', 'part': 'Now', 'index': 0})
check('http: tick', names(get(), 'Now')[0] == ('via http', True))
post({'op': 'move', 'part': 'Now', 'index': 0, 'to': 'Someday'})
check('http: move', names(get(), 'Someday') == [('via http', True)] and 'via http' not in str(names(get(), 'Now')), get())
check('http: the file on disk has it', '- [x] via http' in http_file.read_text(encoding='utf-8'))
check('http: a bad action is 400 and changes nothing', post({'op': 'tick', 'part': 'Now', 'index': 99})[0] == 400)
check('http: the accounts route still answers', 'slots' in json.loads(
    urllib.request.urlopen(base.replace('/todo', '/accounts')).read()))

# 3 Dec 2026 audit: a request must never hang a thread or drop the connection
import http.client  # noqa: E402


def raw(method, path, body=b'', headers=None):
    c = http.client.HTTPConnection('127.0.0.1', srv.server_address[1], timeout=10)
    c.putrequest(method, path, skip_host=True)
    h = {'Host': f'127.0.0.1:{srv.server_address[1]}', 'Content-Type': 'application/json'}
    h.update(headers or {})
    for k, v in h.items():
        c.putheader(k, v)
    c.endheaders(body)
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


check('a negative Content-Length is a 400 at once, not a thread reading forever',
      raw('POST', '/api/todo', b'{}', {'Content-Length': '-5'})[0] == 400)
check('a body over the limit is refused (400), never cut off and read as something else',
      raw('POST', '/api/todo', b'x' * 10, {'Content-Length': '999999999'})[0] == 400)
old_read = server.read_todo
server.read_todo = lambda *a, **k: 1 / 0
code, body = raw('GET', '/api/todo')
server.read_todo = old_read
check('an unexpected error is a JSON 500 with its reason, not a dropped connection',
      code == 500 and 'ZeroDivisionError' in json.loads(body)['error'], (code, body[:120]))

# two writes at once both land (one lock; each writer has its own temp file)
from concurrent.futures import ThreadPoolExecutor as _Pool  # noqa: E402
with _Pool(8) as ex:
    codes = list(ex.map(lambda i: post({'op': 'add', 'part': 'Soon', 'text': f'at once {i}'})[0], range(16)))
soon = [t for t, _ in names(get(), 'Soon')]
check('16 adds at once: every one is in the file', codes == [200] * 16 and all(f'at once {i}' in soon for i in range(16)),
      (codes, soon))
check('no temp file is left behind', not list(http_file.parent.glob(http_file.name + '*.tmp')))
srv.shutdown()
check("write: the owner's own TODO.md was not touched by the tests",
      (real.read_text(encoding='utf-8') if real.is_file() else CANONICAL) == real_text)

# topics: a trailing " #Word" on the item line
TOPIC_SAMPLE = """# To-do: t

## Now
- [ ] fix the door #Fallout
- [x] write docs #Docsmith
- [ ] plain item, no topic
- [ ] issue #5 is text
- [ ] ends with a hash #

## Soon

## Someday

## Done
"""
ttd = server.parse_todo(TOPIC_SAMPLE)
tit = ttd['parts'][0]['items']
check('topic: hand-written item parses into text + topic', (tit[0]['text'], tit[0]['topic']) == ('fix the door', 'Fallout')
      and (tit[1]['text'], tit[1]['topic'], tit[1]['done']) == ('write docs', 'Docsmith', True), tit)
check('topic: item without a topic has none', tit[2]['topic'] is None and tit[2]['text'] == 'plain item, no topic', tit[2])
check('topic: a # that is not a final single word stays text', tit[3] == {'text': 'issue #5 is text', 'done': False, 'topic': None}
      and tit[4]['topic'] is None and tit[4]['text'] == 'ends with a hash #', tit[3:])
check('topic: a sample with topics renders back to the same text', server.render_todo(ttd) == TOPIC_SAMPLE, server.render_todo(ttd))
tf2 = tmp / 'topic-TODO.md'
tf2.write_text(TOPIC_SAMPLE, encoding='utf-8')
server.todo_action(tf2, {'op': 'add', 'part': 'Soon', 'text': 'tagged in text #Work'})
server.todo_action(tf2, {'op': 'add', 'part': 'Soon', 'text': 'tagged by field', 'topic': 'Hub'})
server.todo_action(tf2, {'op': 'add', 'part': 'Soon', 'text': 'no tag'})
soon = [(i['text'], i['topic']) for i in next(p for p in server.read_todo(tf2)['parts'] if p['name'] == 'Soon')['items']]
check('topic: add with a topic (in the text or as a field) writes it, a fresh read shows it',
      soon == [('no tag', None), ('tagged by field', 'Hub'), ('tagged in text', 'Work')], soon)
check('topic: the file holds the readable form', '- [ ] tagged by field #Hub' in tf2.read_text(encoding='utf-8')
      and '- [ ] tagged in text #Work' in tf2.read_text(encoding='utf-8'))
server.todo_action(tf2, {'op': 'tick', 'part': 'Now', 'index': 0})
server.todo_action(tf2, {'op': 'move', 'part': 'Now', 'index': 0, 'to': 'Someday'})
mv = [(i['text'], i['topic'], i['done']) for i in next(p for p in server.read_todo(tf2)['parts'] if p['name'] == 'Someday')['items']]
check('topic: tick and move keep the topic', mv == [('fix the door', 'Fallout', True)], mv)
for bad in ({'op': 'add', 'part': 'Now', 'text': 'x', 'topic': 'two words'}, {'op': 'add', 'part': 'Now', 'text': 'x', 'topic': 5},
            {'op': 'add', 'part': 'Now', 'text': '#Only'}):
    before = tf2.read_text(encoding='utf-8')
    try:
        server.todo_action(tf2, bad)
        ok = False
    except ValueError:
        ok = tf2.read_text(encoding='utf-8') == before
    check(f'topic: refused and file untouched: {bad}', ok)

# topic over HTTP
http_file.write_text(TOPIC_SAMPLE, encoding='utf-8')
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}/api/todo'
code, answer = post({'op': 'add', 'part': 'Now', 'text': 'via http topic', 'topic': 'Fallout'})
first = next(p for p in get()['parts'] if p['name'] == 'Now')['items'][0]
check('http: add with a topic answers 200 and GET /api/todo shows it',
      code == 200 and first == {'text': 'via http topic', 'done': False, 'topic': 'Fallout'}, (code, first))
check('http: the file on disk has the topic', '- [ ] via http topic #Fallout' in http_file.read_text(encoding='utf-8'))
srv.shutdown()

# hand edits: the forms people type, a BOM, CRLF; a page action keeps everything
HAND = ('﻿# To-do: hand\n\n## Now\n- plain bullet\n* [ ] starred\n-[ ] nospace\n- [X] big X\n  - [ ] indented\n'
        '+ [x] plus done\n---\nnote line\n**bold note**\n- [ ]\n\n## Soon\n- [ ] canonical\n\n## Someday\n\n## Done\n')
hd = server.parse_todo(HAND)
hnow = [(i['text'], i['done']) for i in hd['parts'][0]['items']]
check('hand: every typed form parses as an item with the right text and done flag',
      hnow == [('plain bullet', False), ('starred', False), ('nospace', False), ('big X', True),
               ('indented', False), ('plus done', True)], hnow)
check('hand: a BOM before the first "## Now" keeps it a part; the head is the title only',
      hd['parts'][0]['name'] == 'Now' and hd['head'] == '# To-do: hand' and len(hd['parts']) == 4, (hd['head'], hd['parts'][0]['name']))
check('hand: rules, notes and an empty bullet stay in other, not items',
      hd['parts'][0]['other'] == ['---', 'note line', '**bold note**', '- [ ]'], hd['parts'][0]['other'])
check('hand: CRLF file parses the same', server.parse_todo(HAND.replace('\n', '\r\n')) == hd)
hf = tmp / 'hand-TODO.md'
hf.write_bytes(HAND.replace('\n', '\r\n').encode('utf-8'))
server.todo_action(hf, {'op': 'add', 'part': 'Soon', 'text': 'added by page'})
server.todo_action(hf, {'op': 'tick', 'part': 'Now', 'index': 0})
server.todo_action(hf, {'op': 'move', 'part': 'Now', 'index': 1, 'to': 'Someday'})
htext = hf.read_text(encoding='utf-8')
need = ['plain bullet', 'starred', 'nospace', 'big X', 'indented', 'plus done', '---', 'note line', '**bold note**', '- [ ]', 'canonical', 'added by page']
check('hand: after add, tick and move every hand-typed item and non-item line is still in the file',
      all(n in htext for n in need) and '﻿' not in htext and htext.startswith('# To-do: hand\n'), htext)
check('hand: the written file is canonical and a second round trip is unchanged',
      server.render_todo(server.parse_todo(htext)) == htext and '- [x] plain bullet' in htext and '- [ ] starred' in htext)
http_file.write_text(TOPIC_SAMPLE, encoding='utf-8')
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}/api/todo'
before_hand = names(get(), 'Now')
http_file.write_bytes(HAND.replace('\n', '\r\n').encode('utf-8'))           # Notepad: BOM + CRLF, no restart
got = get()
check('hand: a file rewritten by hand shows on the next GET /api/todo, no restart',
      before_hand != names(got, 'Now') and ('starred', False) in names(got, 'Now') and names(got, 'Soon') == [('canonical', False)], names(got, 'Now'))
srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)

# Usage belongs to the login, not the folder: an everyday folder in no slot ("also_read") with the slot's login and newer
# numbers gives the slot its numbers; a folder with another login gives none (owner 3 Dec 2026: account 3 not updating,
# its sessions run in ~/.claude).
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    slot_f = folder(root, 'slot', 'a@x', 10, 10, seen=NOW - timedelta(hours=27))
    every = folder(root, 'everyday', 'a@x', 84, 11, seen=NOW - timedelta(minutes=2))
    other = folder(root, 'other', 'z@x', 1, 1, seen=NOW)
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'also_read': [every, other],
                               'slots': [{'id': 'a', 'folder': slot_f, 'email': 'a@x'},
                                         {'id': 'b', 'folder': folder(root, 'b', 'b@x', 5, 5), 'email': 'b@x'}]}),
                   encoding='utf-8')
    s = {x['id']: x for x in server.status(NOW, reg)['slots']}
    check('same login elsewhere, newer: the slot shows those numbers, not stale',
          s['a']['five']['left'] == 16 and s['a']['week']['left'] == 89 and not s['a']['stale'], s['a'])
    check('same login elsewhere: the slot says where its numbers come from', s['a'].get('usage_from') == every, s['a'])
    check('another login elsewhere: ignored', s['b']['five']['left'] == 95 and s['b'].get('usage_from') == s['b']['folder'],
          s['b'])
    check('the slot login check still reads only the slot folder', s['a']['login_state'] == 'ok', s['a'])

# A slot folder logged in as ANOTHER slot's account (WRONG LOGIN): its numbers belong to that account. The owner of the
# login shows them (not "clean"), the wrong slot shows none and no burn (3 Dec 2026: account 1's folder held account 3's
# login; the hub called account 3 clean and said "burn account 1, then switch to account 3").
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': [
        {'id': 'one', 'folder': folder(root, 'one', 'c@x', 18, 16, seen=NOW - timedelta(minutes=1)), 'email': 'a@x',
         'plan_ends': '2026-12-05'},
        {'id': 'three', 'folder': folder(root, 'three', 'c@x', 0, 0, seen=NOW - timedelta(hours=30)), 'email': 'c@x',
         'plan_ends': '2027-01-30'}]}), encoding='utf-8')
    st = server.status(NOW, reg)
    s = {x['id']: x for x in st['slots']}
    check('cross-slot: the login owner shows the numbers made in the wrong slot folder',
          s['three']['five']['left'] == 82 and s['three']['week']['left'] == 84 and not s['three']['stale']
          and s['three']['usage_from'] == s['one']['folder'], s['three'])
    check('cross-slot: the login owner with fresh usage is not clean, so not the pick',
          not s['three']['clean'] and (st['pool']['pick'] or {}).get('id') != 'three', (s['three']['clean'], st['pool']))
    check('cross-slot: the wrong slot shows no numbers of its own', s['one']['five']['left'] is None
          and s['one']['week']['left'] is None and s['one']['login_state'] == 'WRONG LOGIN', s['one'])
    check('cross-slot: a slot with a login problem gets no burn and no burn next step',
          not s['one']['burn'] and not s['one']['burn_next'], (s['one']['burn'], s['one']['burn_next']))
    check('cross-slot: no last-chance line or renew advice from numbers the slot does not have',
          not s['one']['last_chance'] and not s['one']['advice'], (s['one']['last_chance'], s['one']['advice']))

# Every /api route answers only the hub's own page: a foreign Host (DNS rebinding) or Origin is refused, a POST that is
# not JSON is refused (a cross-site text/plain POST needs no preflight), and TODO.md is not touched.
gf = Path(tempfile.mkdtemp()) / 'TODO.md'
gf.write_text(TOPIC_SAMPLE, encoding='utf-8')
server.TODO = gf
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
gport = srv.server_address[1]


def raw(path, method='GET', body=None, headers=None):
    req = urllib.request.Request(f'http://127.0.0.1:{gport}{path}', method=method, headers=headers or {},
                                 data=body.encode('utf-8') if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


add = json.dumps({'op': 'add', 'part': 'Now', 'text': 'from evil'})
for path in ('/api/accounts', '/api/todo'):
    check(f'guard: GET {path} with a foreign Host is 403', raw(path, headers={'Host': f'evil.example:{gport}'}) == 403)
    check(f'guard: GET {path} from the hub itself is 200', raw(path) == 200)
for headers, why, want in (({'Content-Type': 'text/plain'}, 'a text/plain body (no preflight)', 415),
                           ({'Content-Type': 'application/json', 'Origin': 'http://evil.example'}, 'a foreign Origin', 403),
                           ({'Content-Type': 'application/json', 'Host': 'evil.example'}, 'a foreign Host', 403)):
    check(f'guard: POST /api/todo refused for {why}, file untouched',
          raw('/api/todo', 'POST', add, headers) == want and 'from evil' not in gf.read_text(encoding='utf-8'))


def refused_after_body(path, headers, length='20', send=b'x' * 20):
    """Send the headers, hold the body back, then send it: (answered before the body came, the status line)."""
    with socket.create_connection(('127.0.0.1', gport), timeout=10) as c:
        head = {'Host': f'127.0.0.1:{gport}', 'Content-Type': 'application/json', 'Content-Length': length, **headers}
        c.sendall((f'POST {path} HTTP/1.0\r\n' + ''.join(f'{k}: {v}\r\n' for k, v in head.items()) + '\r\n').encode())
        early = bool(select.select([c], [], [], 0.3)[0])
        if not early:
            c.sendall(send)
        return early, c.makefile('rb').readline().decode().strip()


for path, headers, want in (('/api/todo', {'Origin': 'http://evil.example'}, '403'),
                            ('/api/todo', {'Content-Type': 'text/plain'}, '415'),
                            ('/api/nope', {}, '404')):
    early, line = refused_after_body(path, headers)
    check(f'guard: the {want} for a POST comes only after its body is read', not early and want in line, (early, line))
# a length that lies or is not a number must not hang the refusal
for length in ('5000000', 'lots', '-1'):
    _, line = refused_after_body('/api/todo', {'Origin': 'http://evil.example'}, length, b'x')
    check(f'guard: a foreign POST with Content-Length {length} is still answered 403', '403' in line, line)
check('guard: POST /api/todo as JSON from the hub page origin still works',
      raw('/api/todo', 'POST', add, {'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{gport}'}) == 200
      and 'from evil' in gf.read_text(encoding='utf-8'))
# Browse for the Folder box (folderpick.py): guarded like every POST; the dialog itself is a stand-in here.
import folderpick  # noqa: E402
seen = {}


def fake_pick(start=None):
    seen['start'] = start
    return {'folder': 'F:/picked'}


real_pick, folderpick.pick = folderpick.pick, fake_pick
pick_body = json.dumps({'start': 'F:/development'})
check('pick-folder: a foreign Host is 403 and opens no dialog',
      raw('/api/pick-folder', 'POST', pick_body, {'Content-Type': 'application/json', 'Host': 'evil.example'}) == 403
      and 'start' not in seen)
check('pick-folder: text/plain is 415', raw('/api/pick-folder', 'POST', pick_body, {'Content-Type': 'text/plain'}) == 415)
check('pick-folder: from the hub page is 200 with the start folder passed on',
      raw('/api/pick-folder', 'POST', pick_body, {'Content-Type': 'application/json'}) == 200
      and seen.get('start') == 'F:/development', seen)
folderpick.pick = real_pick
srv.shutdown()
shutil.rmtree(gf.parent, ignore_errors=True)


class Ran:
    def __init__(self, out='', code=0, err=''):
        self.stdout, self.returncode, self.stderr = out, code, err


calls = []


def ran(out='', code=0, err=''):
    def run(cmd, **k):
        calls.append({**k, 'cmd': cmd})
        return Ran(out, code, err)
    return run


r = folderpick.pick('F:/development', run=ran('F:\\development\\hub\r\n'))
check('pick: the chosen folder comes back with forward slashes', r == {'folder': 'F:/development/hub'}, r)
check('pick: the start folder travels in the environment, not the script',
      calls[-1]['env'].get('HUB_PICK_START') == 'F:/development' and 'F:/development' not in ' '.join(calls[-1]['cmd']))
check('pick: Cancel is folder None', folderpick.pick(None, run=ran('')) == {'folder': None})
try:
    folderpick.pick(None, run=ran('', 1, 'boom'))
    check('pick: a failed dialog is a PickError', False)
except folderpick.PickError as e:
    check('pick: a failed dialog is a PickError', 'boom' in str(e), e)
folderpick._lock.acquire()
check('pick: a second click while a dialog is open opens none', folderpick.pick(None, run=ran('X')) == {'folder': None, 'busy': True})
folderpick._lock.release()

# The everyday folder ~/.claude keeps its login one level up, in ~/.claude.json (Claude Code without CLAUDE_CONFIG_DIR).
with tempfile.TemporaryDirectory() as t:
    home = Path(t)
    every = home / '.claude'
    every.mkdir()
    (every / '.claude.json').write_text('{}', encoding='utf-8')  # the real one has no login in it
    (home / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': 'a@x'}}), encoding='utf-8')
    check('~/.claude: the login is read from ~/.claude.json', server.login_of(every) == 'a@x', server.login_of(every))
    other = home / 'not-claude'
    other.mkdir()
    check('another folder never reads the file above it', server.login_of(other) is None, server.login_of(other))

# owner 3 Dec 2026: a usage file with no windows (an empty rate_limits, written by a status line test) is no reading:
# it must not hide an older real one from another folder with the same login, and on its own it counts as missing
with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    real = folder(root, 'real', 'z@x', 40, 60, seen=NOW - timedelta(hours=1))
    empty = folder(root, 'empty', 'z@x')
    (Path(empty) / 'usage-latest.json').write_text(json.dumps({'at': NOW.isoformat(), 'rate_limits': {}}), encoding='utf-8')
    s = server.slot_status({'id': 'e', 'folder': empty, 'email': 'z@x'}, NOW, [real])
    check('empty usage file does not hide the older real one', s['five']['left'] == 60.0 and s['usage_from'] == real,
          (s['five'], s['usage_from']))
    s = server.slot_status({'id': 'e', 'folder': empty, 'email': 'z@x'}, NOW, [])
    check('empty usage file alone counts as missing', s['seen'] is None and s['stale'] and s['five']['left'] is None,
          (s['seen'], s['stale'], s['five']))

# a usage file with odd values is read as "no time" / "unknown", never a crash of the whole state (3 Dec 2026 audit)
for v in (1e20, -5, 'n/a', '2026-12-03T10:00:00', float('inf')):
    try:
        w = server.when(v)
        ok = w is None or w.tzinfo is not None
    except Exception as e:  # noqa: BLE001
        ok, w = False, e
    check(f'when({v!r}) is None or an aware time', ok, w)
for lim in ({'used_percentage': 'n/a', 'resets_at': 1e20}, {'used_percentage': 40, 'resets_at': '2026-12-03T10:00:00'}):
    try:
        w = server.window(lim, NOW)
        ok = True
    except Exception as e:  # noqa: BLE001
        ok, w = False, e
    check(f'window({lim}) does not crash', ok, w)

print(f'hub server tests: {fails} failed')
sys.exit(1 if fails else 0)
