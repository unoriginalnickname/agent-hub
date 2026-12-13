"""Tests for the redesign's server side: backlog.py, drivers.py, server.recommend / needs_you / state and the routes
/api/state, /api/backlog, /api/drivers, POST /api/driver. Fake backlog and driver folders only; the real driver.py is
never run (act() gets a fake runner). py -3 F:/development/hub/tests/test_state.py"""
import json
import re
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backlog  # noqa: E402
import drivers  # noqa: E402
import server  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


TMP = Path(tempfile.mkdtemp(prefix='hub-state-'))
TODAY = date(2026, 12, 3)


# ------------------------------------------------------------------------------------------------------------ backlog
def card_file(folder, n, status, title='T', created='2026-12-01T10:00:00Z', updated='2026-12-02T10:00:00Z', labels=(),
              deps=(), ac='', folded=False, priority='medium'):
    folder.mkdir(parents=True, exist_ok=True)
    lab = '\n'.join(f'  - {l}' for l in labels) if labels else ''
    t = f"title: >-\n  {title}\n  second line" if folded else f"title: '{title}'"
    dep = ('dependencies:\n' + '\n'.join(f'  - TASK-{d}' for d in deps)) if deps else 'dependencies: []'
    text = (f"---\nid: TASK-{n}\n{t}\nstatus: {status}\nassignee: []\ncreated_date: '{created}'\n"
            f"updated_date: '{updated}'\nlabels:{chr(10) + lab if lab else ' []'}\n{dep}\npriority: {priority}\n"
            f"ordinal: {n}000\n---\n\n## Description\n\nx\n\n## Acceptance Criteria\n<!-- AC:BEGIN -->\n{ac}<!-- AC:END -->\n"
            "\n## Notes\n- [ ] not a criterion\n")
    (folder / f'task-{n} - x.md').write_text(text, encoding='utf-8')


BL = TMP / 'backlog'
card_file(BL / 'tasks', 1, 'Done', updated='2026-12-03T09:00:00Z')
card_file(BL / 'tasks', 2, 'Awaiting Review', title="it''s a review", labels=('tooling', 'testing'),
          ac='- [x] #1 a\n- [ ] #2 b\n')
card_file(BL / 'tasks', 3, 'Blocked', labels=('tooling',), folded=True, title='Folded')
card_file(BL / 'tasks', 4, 'Planned', deps=(1,), priority='low')        # its dependency is Done: ready
card_file(BL / 'tasks', 5, 'Planned', deps=(3,), priority='high')       # waits on a blocked card: not ready
card_file(BL / 'tasks', 6, 'Queue', created='2026-10-01T00:00:00Z', updated='2026-10-02T00:00:00Z', priority='high')
card_file(BL / 'archive' / 'tasks', 7, 'Planned', created='2026-11-20T00:00:00Z', updated='2026-11-25T00:00:00Z')
(BL / 'tasks' / 'notes.md').write_text('no front matter', encoding='utf-8')

cs = {c['n']: c for c in backlog.cards(BL)}
check('backlog: every card with an id read, a file without one skipped', sorted(cs) == [1, 2, 3, 4, 5, 6, 7], sorted(cs))
check("backlog: quoted title with '' unquoted", cs[2]['title'] == "it's a review", cs[2]['title'])
check('backlog: a folded >- title is its lines joined', cs[3]['title'] == 'Folded second line', cs[3]['title'])
check('backlog: block list of labels', cs[2]['labels'] == ['tooling', 'testing'], cs[2]['labels'])
check('backlog: acceptance checks counted inside the AC block only', (cs[2]['checks'], cs[2]['ticked']) == (2, 1),
      (cs[2]['checks'], cs[2]['ticked']))
check('backlog: an archived card is closed whatever its status', cs[7]['archived'] and not cs[7]['open'])
s = backlog.summary(BL, TODAY)
t = s['tiles']
check('backlog: tiles', (t['cards'], t['open'], t['awaiting_review'], t['blocked'], t['checks_ticked_pct'])
      == (7, 5, 1, 1, 50), t)
check('backlog: waiting on you = Awaiting Review + Blocked', [c['n'] for c in s['waiting_on_you']] == [2, 3],
      s['waiting_on_you'])
check('backlog: ready = Planned/Queue with every dependency Done, by priority', [c['n'] for c in s['ready']] == [6, 4],
      s['ready'])
tr = {d['day']: d for d in s['trend']}
check('backlog: trend has 12 days ending today', len(s['trend']) == 12 and s['trend'][-1]['day'] == '2026-12-03')
check('backlog: created per day (5 cards on 1 Dec), closed per day (card 1 on 3 Dec)',
      tr['2026-12-01']['created'] == 5 and tr['2026-12-03']['closed'] == 1, (tr['2026-12-01'], tr['2026-12-03']))
od = {d['day']: d['open'] for d in s['open_by_day']}
check('backlog: open by day over 29 days; today = the open count', len(od) == 29 and od['2026-12-03'] == 5, od)
check('backlog: archived card 7 open 20-24 Nov, closed from 25 Nov',
      od['2026-11-22'] == 2 and od['2026-11-26'] == 1, (od['2026-11-22'], od['2026-11-26']))
check('backlog: untouched longest first', s['untouched'][0]['n'] == 6, s['untouched'][:1])
check('backlog: open by label', s['by_label'][0] == {'label': 'tooling', 'n': 2}, s['by_label'])

# ------------------------------------------------------------------------------------------------------------ drivers
FO = TMP / 'fallout'
EVERY = str(drivers.EVERYDAY)


def driver_home(card, jobs, owner='', pause=None, account='', finish=False):
    h = FO / 'out' / str(card) / 'driver'
    (h / 'jobs').mkdir(parents=True)
    (h / 'state.json').write_text(json.dumps({'jobs': {j: {'id': j, 'status': st, 'triage': tr} for j, st, tr in jobs},
                                              'planner': None, 'suite_green_at': '2026-12-02 12:00:00'}), encoding='utf-8')
    if owner:
        (h / 'OWNER.md').write_text(owner, encoding='utf-8')
    if pause is not None:
        (h / 'PAUSE').write_text(pause, encoding='utf-8')
    if finish:
        (h / 'FINISH').write_text('x', encoding='utf-8')
    if account:
        (h / 'account.txt').write_text(account, encoding='utf-8')
    (h / 'driver.log').write_text('2026-12-03 10:00:00 first\n2026-12-03 10:01:00 last line\n', encoding='utf-8')
    for j, _, _ in jobs:
        (h / 'jobs' / f'{j}.md').write_text(f'# {j}\n', encoding='utf-8')
    return h


slots = [{'id': 'account1', 'label': 'Account 1', 'folder': str(Path.home() / '.claude-account1'),
          'driver_flag': '-Account 1', 'login_state': 'ok'},
         {'id': 'account2', 'label': 'Account 2', 'folder': str(Path.home() / '.claude-account2'),
          'driver_flag': '-Account 2', 'login_state': 'WRONG LOGIN'},
         {'id': 'liar', 'label': 'Liar', 'folder': str(Path.home() / '.claude-account3'), 'driver_flag': '-Account 1',
          'login_state': 'ok'},
         {'id': 'every', 'label': 'Everyday', 'folder': EVERY, 'driver_flag': '-Account 9', 'login_state': 'ok'}]
owner = '\n'.join([
    '- 2026-12-01 09:00:00 an old question, answered below',
    '- 2026-12-01 10:00:00 (answered) owner: do it',
    '- 2026-12-01 11:00:00 (info) just so you know',
    '- 2026-12-01 11:30:00 none',
    '- 2026-12-01 12:00:00 full mock suite RED on fleet/task-700 at abc (settled: green at 2 Dec 12:00)',
    '- 2026-12-02 13:00:00 full mock suite RED on fleet/task-700 at def',
    '- 2026-12-02 14:00:00 (decide) Parked job: job-002-two stopped. land, rewrite or drop',
    '- 2026-12-02 14:30:00 (decide) Parked job: job-004-gone was resolved already',
    '- 2026-12-02 15:00:00 (decide) job job-003-three asks for the full live suite (over 1 hour): say yes or drop',
    '- 2026-12-02 16:00:00 the newest main could not be merged into fleet/task-700, these files clash: a.md',
    '- 2026-12-02 17:00:00 should the card close itself?',
])
driver_home(700, [('job-001-one', 'done', ''), ('job-002-two', 'parked', 'owner'), ('job-003-three', 'todo', ''),
                  ('job-004-gone', 'resolved', '')], owner,
            pause='2026-12-03 09:00:00 paused by: me (Claude session x); why: owner review', account=EVERY)
driver_home(701, [('job-001-a', 'done', ''), ('job-002-b', 'resolved', '')], account=slots[0]['folder'])
driver_home(702, [('job-001-a', 'done', ''), ('job-002-b', 'todo', '')])
(FO / 'out' / 'notacard' / 'driver').mkdir(parents=True)
(FO / 'out' / 'notacard' / 'driver' / 'state.json').write_text('{}', encoding='utf-8')

ds = drivers.drivers(slots, {'700': 'In Progress', '701': 'Done', '702': 'In Progress'}, FO)
by = {d['card']: d for d in ds['drivers']}
check('drivers: every numbered card folder with a state.json', sorted(by) == ['700', '701', '702'], sorted(by))
d7 = by['700']
check('drivers: paused, with when, who and why from PAUSE',
      d7['state'] == 'paused' and d7['pause'] == {'at': '2026-12-03 09:00:00', 'by': 'me (Claude session x)',
                                                  'why': 'owner review'}, d7['pause'])
check('drivers: jobs done of total', d7['jobs']['done'] == 1 and d7['jobs']['total'] == 4, d7['jobs'])
check('drivers: an account.txt of the everyday login is flagged', d7['account']['everyday']
      and d7['account']['label'] == 'everyday login', d7['account'])
check('drivers: an account.txt of a slot names the slot', by['701']['account']['slot'] == 'account1', by['701']['account'])
check('drivers: the card is Done -> done; jobs left on an open card -> idle',
      by['701']['state'] == 'done' and by['702']['state'] == 'idle', (by['701']['state'], by['702']['state']))
check('drivers: order paused, idle, done', [d['card'] for d in ds['drivers']] == ['700', '702', '701'])
check('drivers: last log line', d7['last_log']['text'] == '2026-12-03 10:01:00 last line', d7['last_log'])
kinds = [(x['kind'], x['job']) for x in d7['decisions']]
check('drivers: open lines = after the last (answered), no (info), no "none", no settled red suite, no resolved job',
      kinds == [('suite_red', None), ('parked', 'job-002-two'), ('full_live', 'job-003-three'), ('main_clash', None),
                ('question', None)], kinds)
check('drivers: decision actions', d7['decisions'][1]['actions'] == ['land', 'rewrite', 'drop']
      and d7['decisions'][2]['actions'] == ['yes', 'drop'], d7['decisions'])
check('drivers: the decision text has no (decide) marker', not any('(decide)' in x['text'] for x in d7['decisions']))
check('drivers: the same rule as driver.py (no lock file: not running)', not d7['running'])

# a lock held by another handle reads as running (msvcrt: the byte lock is per handle)
try:
    import msvcrt
    lk = FO / 'out' / '702' / 'driver' / 'driver.lock'
    f = open(lk, 'a+b')
    f.seek(0)
    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    check('drivers: a held driver.lock = running', drivers.drivers(slots, {}, FO)['drivers'][0]['state'] == 'running')
    f.seek(0)
    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    f.close()
    check('drivers: a free driver.lock = not running', not drivers.held(lk))
except ImportError:
    print('SKIP lock test (not Windows)')

# ------------------------------------------------------------------------------------------------------------ actions
st = {'slots': [dict(s, five={'left': 50}, week={'left': 50}, seen='x', burn=[]) for s in slots]}
argv, acc = drivers.command({'card': '700', 'op': 'start', 'account': 'account1'}, st, FO)
check('start: driver.py -Card n -Account k from the slot flag', argv[-4:] == ['-Card', '700', '-Account', '1']
      and argv[-5].endswith('driver.py') and acc == 'account1', argv)
argv, acc = drivers.command({'card': '700', 'op': 'start'}, st, FO)
check('start: no account given -> the recommended one', acc == 'account1', acc)
for req, why in (({'card': '700', 'op': 'start', 'account': 'account2'}, 'a slot whose login is not ok'),
                 ({'card': '700', 'op': 'start', 'account': 'every'}, 'the everyday folder'),
                 ({'card': '700', 'op': 'start', 'account': 'liar'}, 'a flag that names another folder'),
                 ({'card': '700', 'op': 'start', 'account': 'nobody'}, 'an unknown account'),
                 ({'card': 'x; rm', 'op': 'go'}, 'a card that is no number'),
                 ({'card': '700', 'op': 'pause'}, 'pause without a reason'),
                 ({'card': '700', 'op': 'explode'}, 'an unknown op'),
                 ({'card': '700', 'op': 'drop', 'job': '../x'}, 'drop of no job id')):
    try:
        drivers.command(req, st, FO)
        check(f'refused: {why}', False, 'accepted')
    except drivers.DriverError:
        check(f'refused: {why}', True)
argv, _ = drivers.command({'card': '700', 'op': 'pause', 'why': ' owner   review '}, st, FO)
check('pause: -Pause -Why with the reason', argv[-3:] == ['-Pause', '-Why', 'owner review'], argv)
check('go / finish', drivers.command({'card': '7', 'op': 'go'}, st, FO)[0][-1] == '-Go'
      and drivers.command({'card': '7', 'op': 'finish'}, st, FO)[0][-1] == '-Finish')
argv, _ = drivers.command({'card': '700', 'op': 'drop', 'job': 'job-002-two'}, st, FO)
check('drop: -Resolve <job> -Why', argv[-4:-1] == ['-Resolve', 'job-002-two', '-Why'], argv)

seen = {}


def fake_run(argv, **kw):
    seen.update(argv=argv, env=kw.get('env'), cwd=kw.get('cwd'))
    return type('R', (), {'returncode': seen.get('code', 0), 'stdout': 'paused: nothing new starts', 'stderr': ''})()


import os  # noqa: E402
os.environ['CLAUDE_CONFIG_DIR'] = 'C:/should/not/pass'
os.environ['CLAUDECODE'] = '1'
r = drivers.act({'card': '700', 'op': 'pause', 'why': 'x'}, st, fake_run, FO)
check('act: runs driver.py and returns its words', r['ok'] and r['output'] == 'paused: nothing new starts', r)
check('act: no CLAUDE_CONFIG_DIR or session marker handed on (driver.py sets the account itself)',
      'CLAUDE_CONFIG_DIR' not in seen['env'] and 'CLAUDECODE' not in seen['env'])
seen['code'] = 2
try:
    drivers.act({'card': '700', 'op': 'go'}, st, fake_run, FO)
    check('act: a driver.py refusal is an error', False)
except drivers.DriverError as e:
    check('act: a driver.py refusal is an error, with its words', 'paused' in str(e), e)
r = drivers.act({'card': '700', 'op': 'yes', 'job': 'job-003-three', 'why': 'owner 3 Dec: run it'}, st, root=FO)
jf = (FO / 'out' / '700' / 'driver' / 'jobs' / 'job-003-three.md').read_text(encoding='utf-8')
OWNER_YES = re.compile(r'^[ \t]*OWNER-YES FULL-LIVE:[ \t]*\d\S*[ \t]+\S', re.M)   # driver.py's own pattern
check("yes: the job file gets the line driver.py's OWNER_YES pattern accepts", bool(OWNER_YES.search(jf)), jf)
try:
    drivers.act({'card': '700', 'op': 'yes', 'job': 'job-003-three', 'why': ''}, st, root=FO)
    check('yes: refused without the owner words', False)
except drivers.DriverError:
    check('yes: refused without the owner words', True)

# ---------------------------------------------------------------------------------------------------- recommend rule
def sl(i, five, week, login='ok', state='active', burn=(), urgency=None, seen='x'):
    return {'id': i, 'label': i, 'five': {'left': five}, 'week': {'left': week}, 'login_state': login, 'state': state,
            'burn': list(burn), 'burn_next': {'urgency': urgency, 'text': f'burn {i}'} if urgency else None, 'seen': seen}


R = server.recommend
check('recommend: most usable now (min of 5h and week)',
      R([sl('a', 90, 20), sl('b', 50, 60)])['id'] == 'b')
check('recommend: a dry account (usable < 1) is never picked', R([sl('a', 0, 90), sl('b', 5, 5)])['id'] == 'b')
check('recommend: lapsed or login not ok never', R([sl('a', 99, 99, state='lapsed'), sl('b', 99, 99, login='WRONG LOGIN'),
                                                   sl('c', 10, 10)])['id'] == 'c')
check('recommend: burn first, last day before soon', R([sl('a', 99, 99), sl('b', 30, 30, burn=['x'], urgency='soon'),
                                                       sl('c', 20, 20, burn=['x'], urgency='today')])['id'] == 'c')
check('recommend: the why of a burn is its next step', R([sl('c', 20, 20, burn=['x'], urgency='today')])['why'] == 'burn c')
check('recommend: never seen = full (100)', R([sl('a', None, None, seen=None), sl('b', 90, 90)])['id'] == 'a')
check('recommend: under 5% usable is spent, never picked', R([sl('a', 50, 1), sl('b', 6, 6)])['id'] == 'b')
check('recommend: known usage before unknown, even a burning one',
      R([sl('a', None, None, seen='2026-12-03T10:00:00', burn=['x'], urgency='today'), sl('b', 40, 40)])['id'] == 'b')
check('recommend: unknown usage still picked when nothing known is left', R([sl('a', None, None, seen='2026-12-03T10:00:00'), sl('b', 2, 2)])['id'] == 'a')
check('recommend: nothing usable -> None', R([sl('a', 0, 0)]) is None)
check('recommend: Start agent uses the same rule', __import__('launch').best_slot([sl('a', 90, 20), sl('b', 50, 60)]) == 'b')

# --------------------------------------------------------------------------------------------- needs you and routes
acc = {'slots': [dict(sl('account1', 50, 50), login_state='WRONG LOGIN'),
                 dict(sl('b', 50, 50, burn=['x'], urgency='today'))],
       'pool': {'swap_out': {'id': 'b', 'label': 'b', 'when': 'now'}}}
ny = server.needs_you(acc, s, ds)
order = [x['kind'] for x in ny]
check('needs you: login, decide, review, blocked, swap, burn, driver reports, in that order',
      order == ['login', 'decide', 'decide', 'review', 'blocked', 'swap', 'burn', 'driver_report', 'driver_report',
                'driver_report'], order)
check('needs you: a decide item carries card, job and its buttons',
      ny[1]['card'] == '700' and ny[1]['job'] == 'job-002-two' and ny[1]['actions'] == ['land', 'rewrite', 'drop'], ny[1])

backlog.BACKLOG, drivers.FALLOUT = BL, FO
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]


def call(path, method='GET', body=None, headers=None):
    h = {'Content-Type': 'application/json'} if body is not None else {}
    h.update(headers or {})
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


code, body = call('/api/state')
check('GET /api/state: 200 with the picture', code == 200 and {'recommended', 'needs_you', 'accounts', 'drivers',
                                                                'backlog', 'todo_now'} <= set(body), (code, list(body)))
check('GET /api/state: drivers and backlog from the fake folders', {d['card'] for d in body['drivers']} == {'700', '701', '702'}
      and body['backlog']['tiles']['open'] == 5, body.get('drivers'))
code, body = call('/api/backlog')
check('GET /api/backlog', code == 200 and body['tiles']['cards'] == 7, code)
code, body = call('/api/drivers')
check('GET /api/drivers', code == 200 and len(body['drivers']) == 3 and body['decisions'], code)
check('GET /api/nothing: 404', call('/api/nothing')[0] == 404)
for path in ('/api/state', '/api/backlog', '/api/drivers'):
    check(f'guard: GET {path} with a foreign Host is 403', call(path, headers={'Host': f'evil.example:{port}'})[0] == 403)
check('guard: POST /api/driver as text/plain is 415',
      call('/api/driver', 'POST', {'card': '700', 'op': 'go'}, {'Content-Type': 'text/plain'})[0] == 415)
check('guard: POST /api/driver from a foreign Origin is 403',
      call('/api/driver', 'POST', {'card': '700', 'op': 'go'}, {'Origin': 'http://evil.example'})[0] == 403)
code, body = call('/api/driver', 'POST', {'card': '700', 'op': 'explode'})
check('POST /api/driver: a refused op is 400 with the reason', code == 400 and 'unknown op' in body['error'], (code, body))
srv.shutdown()
shutil.rmtree(TMP, ignore_errors=True)

print(f'hub state tests: {fails} failed')
sys.exit(1 if fails else 0)
