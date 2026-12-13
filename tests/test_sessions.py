"""Tests for sessions.py and the card part of Start agent: Work on this / Review with an agent (a drafted first message),
who is on which card, handoffs (write, list, Continue in a new agent), the /api routes and Needs you.
No real terminal opens (the opener is a recorder); backlog, handoffs, launch.log and account folders are temp folders.
  py -3 F:/development/hub/tests/test_sessions.py
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import backlog  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402
import sessions  # noqa: E402

os.environ.pop('HUB_CARD', None)  # TASK-719: an agent tab on a card has HUB_CARD set and launch.build copies the environment

fails = 0
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def refused(name, fn, exc=ValueError):
    try:
        fn()
        check(f'refused: {name}', False, 'accepted')
    except exc as e:
        check(f'refused: {name}', True)
        return str(e)


tmp = Path(tempfile.mkdtemp(prefix='hub-sessions-'))
bl = tmp / 'backlog'
(bl / 'tasks').mkdir(parents=True)
(bl / 'archive').mkdir()
for n, title, status in ((7, 'Make the thing', 'Planned'), (8, "Owner's review", 'Awaiting Review')):
    (bl / 'tasks' / f'task-{n} - x.md').write_text(
        f"---\nid: TASK-{n}\ntitle: \"{title}\"\nstatus: {status}\ncreated_date: '2026-12-01'\n---\n\nbody\n",
        encoding='utf-8')
backlog.BACKLOG = bl
sessions.HANDOFFS = tmp / 'handoffs'
log = tmp / 'launch.log'
sessions.LOG = launch.LOG = log
sessions.live_tabs = lambda: {'11': True, '12': False}        # no real "Agent terminals"
fallout = tmp / 'fallout'
fallout.mkdir()
launch.CARD_FOLDER = str(fallout)

slots = []
for n in (1, 2):
    f = tmp / f'account{n}'
    f.mkdir()
    (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': f'{n}@x'}}), encoding='utf-8')
    slots.append({'id': f'account{n}', 'label': f'Account {n}', 'folder': str(f), 'email': f'{n}@x'})
registry = tmp / 'accounts.json'
registry.write_text(json.dumps({'slots': slots}), encoding='utf-8')
st = server.status(registry=registry)
for s in st['slots']:
    s['week'] = {'left': 80}

# --------------------------------------------------------------------------------------------- the drafted message
c7 = sessions.card_of(7)
w = sessions.first_message('work', c7)
check('work: names the card, its title, status and file, and how to leave a handoff',
      'TASK-7 Make the thing' in w and 'Planned' in w and c7['file'] in w and '-Handoff -Card 7' in w, w)
check("work: hands in with a SELF-REVIEW line against doc-3 and Awaiting Review (fallout TASK-715: that starts the review)",
      'SELF-REVIEW:' in w and 'doc-3' in w and "-Status 'Awaiting Review'" in w, w)
r = sessions.first_message('review', sessions.card_of(8))
check("review: checks every acceptance check, ends with a VERDICT line under THE merge rule (title with a quote read)",
      "TASK-8 Owner's review" in r and 'VERDICT: MERGE' in r and 'THE merge rule' in r
      and 'owner decides' not in r, r)  # fallout TASK-717: the merge rule (owner 6 Dec 2026), not "the owner decides"
# fallout TASK-715 (PLAN REVIEW C3): the review message says what backlog-note.py and the review pipeline need
check("review: reads the SELF-REVIEW, does a second pass, FIX = In Progress + Next: or LEFT:, MERGE = TESTS GREEN line",
      'SELF-REVIEW' in r and 'second pass' in r and "-Status 'In Progress'" in r and 'Next:' in r and 'LEFT:' in r
      and 'TESTS GREEN:' in r and 'OWNER CHECK:' in r and 'review_pipeline' in r and 'Do not change' not in r, r)
# fallout TASK-724: every reviewer tests the rules a change adds at their edges and reproduces each finding
check("review: lists the rules the change adds, tests each at its edges, RULES CHECKED: line",
      all(x in r for x in ('rules the change adds', 'at its edges', 'limits', 'missing card', 'two at once',
                           'choice between', 'RULES CHECKED:')), r)
check("review: each finding has a REPRODUCED: line; unreproduced = dropped or UNPROVEN, never alone a FIX",
      'REPRODUCED:' in r and 'UNPROVEN' in r and 'never alone' in r, r)
refused('a card that does not exist', lambda: sessions.card_of(99), sessions.SessionError)
refused('a card that is not a number', lambda: sessions.card_of('x'), sessions.SessionError)
refused('an unknown kind', lambda: sessions.first_message('nap', c7), sessions.SessionError)
refused('continue without a handoff', lambda: sessions.first_message('continue', c7), sessions.SessionError)
check('a message starting with - is still the prompt, not an option', sessions.clean_message('--help me') == ' --help me')
refused('an empty message', lambda: sessions.clean_message('  '), sessions.SessionError)
refused('a message too long for the command line', lambda: sessions.clean_message('x' * 9000), sessions.SessionError)

# ------------------------------------------------------------------------------------------- launch from a card
b = launch.build({'card': 7, 'account': 'account1'}, st, run_dir=tmp / 'run')
check('Work on this: the prompt is the first claude argument (before --tools can swallow it)',
      b['claude_args'][0].startswith(launch.with_opening('Work on TASK-7')) and b['claude_args'][1] == '--tools', b['claude_args'][:2])
check('Work on this: the prompt travels in HUB_PROMPT, never in the command text',
      b['env'].get('HUB_PROMPT') == b['claude_args'][0] and b['claude_args'][0][:20] not in b['argv'][-1]
      and '& claude $p ' in b['argv'][-1], b['argv'][-1][:200])

# the real pwsh runs the real command, with a stand-in claude that prints its arguments: a title or message full of
# quote characters PowerShell knows (ASCII and curly), $(), backticks and ; must arrive as ONE argument and run nothing
import subprocess  # noqa: E402
evil = "owner’s view'; Write-Host PWNED; ‘x‚‛ $(Write-Host PWNED2) `n \"q\" ; exit"
be = launch.build({'card': 7, 'account': 'account1', 'message': evil}, st, run_dir=tmp / 'evil')


def finished(message, b):   # as build sends it: the opening, the message, the finish block with this agent's own relay
    return launch.with_opening(
        launch.with_finish(message, b['name'], launch.relay_command(b['folder'], b['profile'], card=b['card'])))


stub = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; function claude { Write-Output ('ARGS=' + ($args | ConvertTo-Json -Compress)) }; "
pw = subprocess.run([be['argv'][0], '-NoLogo', '-NoProfile', '-Command', stub + be['argv'][-1]], env=be['env'],
                    capture_output=True, text=True, encoding='utf-8', timeout=60)
got = next((l[5:] for l in pw.stdout.splitlines() if l.startswith('ARGS=')), None)
check('quote characters in a message arrive as one argument and run nothing (real pwsh)',
      got is not None and json.loads(got)[0] == finished(evil, be) and not {'PWNED', 'PWNED2'} & {l.strip() for l in pw.stdout.splitlines()},
      (ascii(json.loads(got)[0]) if got else None, ascii(evil), pw.stderr[-300:]))
check('every quote PowerShell knows is doubled by ps_quote',
      launch.ps_quote("a’b") == "'a’’b'" and launch.ps_quote("‘‚‛'") == "'" + "‘‘‚‚‛‛''" + "'")
check('a card session: the Fallout folder by default, HUB_CARD set, the card in the tab name',
      Path(b['folder']) == fallout and b['env']['HUB_CARD'] == '7' and 'TASK-7' in b['name']
      and b['env']['CLAUDE_CONFIG_DIR'] == slots[0]['folder'], (b['folder'], b['name']))
b2 = launch.build({'card': 8, 'kind': 'review', 'message': "check it's done", 'folder': str(tmp)}, st, run_dir=tmp / 'r')
check("the owner's edited message is sent as is (between the opening and the finish block); a folder given wins",
      b2['claude_args'][0] == finished("check it's done", b2) and b2['kind'] == 'review' and Path(b2['folder']) == tmp, b2['claude_args'][0])
b3 = launch.build({}, st, run_dir=tmp / 'r3')
check('no card: no prompt, no HUB_CARD (Start agent as before)',
      b3['claude_args'][0] == '--tools' and 'HUB_CARD' not in b3['env'] and b3['card'] is None, b3['claude_args'][:1])
for req, why in (({'card': 99}, 'unknown card'), ({'card': 7, 'kind': 'nap'}, 'unknown kind'),
                 ({'handoff': '../x'}, 'a handoff id with a path'), ({'handoff': '20261203-101010-task-7'}, 'missing handoff'),
                 ({'card': 7, 'message': ''}, 'empty message')):
    refused(why, lambda req=req: launch.build(req, st, run_dir=tmp / 'r4'), launch.LaunchError)

opened = []
res = launch.launch({'card': 7, 'account': 'account2'}, st, opener=lambda *a, **kw: (opened.append(a), ('11', ''))[1], log=log)
line = json.loads(log.read_text(encoding='utf-8').splitlines()[-1])
check('the launch log carries the card and the kind', line.get('card') == 7 and line.get('kind') == 'work'
      and res['card'] == 7 and res['tab'] == '11', line)

# --------------------------------------------------------------------------------------------------- handoffs
h = sessions.write_handoff({'text': '# Half done\n\nThe parser works; the writer is next.', 'card': '7',
                            'account': 'account2'})
check('handoff written: file in handoffs/, card, account, title = its first line',
      Path(h['path']).parent == sessions.HANDOFFS and h['card'] == 7 and h['account'] == 'account2'
      and h['title'] == 'Half done' and h['continued'] == [], h)
h2 = sessions.write_handoff({'text': 'loose notes'})
check('two handoffs in one second get two files', h2['id'] != h['id'] and h2['card'] is None, (h['id'], h2['id']))
refused('a handoff with no text', lambda: sessions.write_handoff({'text': ' '}), sessions.SessionError)
refused('a handoff on an unknown card', lambda: sessions.write_handoff({'text': 'x', 'card': 99}), sessions.SessionError)
refused('an account name with a path in it', lambda: sessions.write_handoff({'text': 'x', 'account': '../../x'}),
        sessions.SessionError)
check('handoffs by card', [x['id'] for x in sessions.handoffs(card=7)] == [h['id']], sessions.handoffs(card=7))

c = launch.build({'handoff': h['id']}, st, run_dir=tmp / 'r5')
check('Continue in a new agent: kind continue, the card from the handoff, the prompt names the handoff file',
      c['kind'] == 'continue' and c['card'] == 7 and h['path'] in c['claude_args'][0] and c['env']['HUB_HANDOFF'] == h['id'],
      c['claude_args'][0])
launch.launch({'handoff': h['id']}, st, opener=lambda *a, **kw: ('12', ''), log=log)
hs = {x['id']: x for x in sessions.handoffs()}
check('a continued handoff records who continued it; the other is still open',
      len(hs[h['id']]['continued']) == 1 and hs[h2['id']]['continued'] == [], hs)

# --------------------------------------------------------------------------------------------------- sessions
ss = sessions.sessions(tabs={'11': True, '12': False}, labels={'account2': 'Account 2'})
check('sessions: newest first, only launches with a card or handoff, alive from the tabs',
      [(x['tab'], x['alive']) for x in ss] == [('12', False), ('11', True)] and ss[1]['label'] == 'Account 2', ss)
oc = sessions.on_card(ss)
check('on a card: only running sessions (an ended tab is not "on" it)', list(oc) == ['7'] and oc['7'][0]['tab'] == '11', oc)
check('agent terminals not running: aliveness unknown, the session still shows',
      sessions.on_card(sessions.sessions(tabs=None))['7'][0]['alive'] is None)

# ------------------------------------------------------------------------------------------------- the /api routes
real_status = server.status
server.status = lambda now=None, registry=registry: real_status(now, registry)
hub = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
port = hub.server_address[1]
threading.Thread(target=hub.serve_forever, daemon=True).start()


def call(method, path, body=None, headers=None):
    h = {'Host': f'127.0.0.1:{port}', 'Content-Type': 'application/json'} | (headers or {})
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


code, o = call('GET', '/api/launch?card=8&kind=review')
check('GET /api/launch?card=8&kind=review: the sheet (folder, drafted message, who is on it)',
      code == 200 and o['card'] == 8 and o['kind'] == 'review' and o['message'].startswith('Review TASK-8')
      and Path(o['folder']) == fallout and o['on_card'] == [] and o['account'], o)
code, o = call('GET', '/api/launch?card=7')
check('the sheet for a card shows the session already on it', [x['tab'] for x in o.get('on_card', [])] == ['11'], o)
code, o = call('GET', '/api/launch?card=99')
check('the sheet for an unknown card says so (the rest still answers)', code == 200 and 'TASK-99' in o['sheet_error'], o)
code, o = call('GET', '/api/launch')
check('GET /api/launch without a card: no sheet', code == 200 and 'message' not in o and 'sheet_error' not in o, o)
code, o = call('POST', '/api/handoff', {'text': 'from the api', 'card': 8})
check('POST /api/handoff writes one', code == 200 and o['card'] == 8 and Path(o['path']).is_file(), o)
code, o = call('POST', '/api/handoff', {'text': ''})
check('POST /api/handoff with no text: 400', code == 400, (code, o))
code, o = call('POST', '/api/handoff', {'text': 'x'}, {'Origin': 'http://evil.example'})
check('POST /api/handoff from another site: 403', code == 403, (code, o))
code, o = call('GET', '/api/handoffs?card=8')
check('GET /api/handoffs?card=8', code == 200 and [x['card'] for x in o['handoffs']] == [8], o)
code, o = call('GET', '/api/handoffs?card=x')
check('GET /api/handoffs?card=x: 400', code == 400, (code, o))
code, o = call('GET', '/api/sessions')
check('GET /api/sessions: the sessions and who is on which card', code == 200 and list(o['on_card']) == ['7']
      and o['sessions'][-1]['label'] == 'Account 2', o)

st_page = server.state()
kinds = [(x['kind'], x.get('card')) for x in st_page['needs_you'] if x['kind'] == 'handoff']
check('Needs you: one line per handoff nobody continued (the continued one is gone)',
      sorted(kinds, key=str) == sorted([('handoff', None), ('handoff', 8)], key=str), kinds)
check('/api/state: on_card and the open handoffs',
      list(st_page['on_card']) == ['7'] and h['id'] not in [x['id'] for x in st_page['handoffs']], st_page['on_card'])

hub.shutdown()
print(f'hub sessions tests: {fails} failed')
sys.exit(1 if fails else 0)
