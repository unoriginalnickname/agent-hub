"""Tests for the account guard and Log in (TASK-655 b2, owner 3 Dec 2026: "we always get the wrong account logged in
there. They need to be separate from the main ... make sure that the hub has the methodology to load the right account
there ... They shouldn't be touching my regular terminal login").
  1. a launch refuses a slot whose login is not ok (WRONG LOGIN, not logged in, ...), also when picked by hand;
  2. Log in: POST /api/login opens a tab with CLAUDE_CONFIG_DIR=<slot folder>, titled with the registry email;
  3. guard: every launch and log-in env, for every slot (the real accounts.json and fake ones), has CLAUDE_CONFIG_DIR =
     the slot folder, never the everyday ~/.claude or empty, and no session marker of the starting process.
No real terminal opens (the tab opener is a recorder) and no account folder is written: the fake slots are temp folders.
  py -3 F:/development/hub/tests/test_login.py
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
import launch  # noqa: E402
import server  # noqa: E402

fails = 0
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
EVERYDAY = Path.home() / '.claude'
MARKERS = {'CLAUDECODE': '1', 'CLAUDE_CODE_ENTRYPOINT': 'cli', 'CLAUDE_CODE_SSE_PORT': '1234',
           'CLAUDE_CODE_PLUGIN_DIRS': 'C:/x', 'CLAUDE_CODE_SESSION_ID': 's', 'CLAUDE_PID': '9', 'AI_AGENT': 'claude',
           'CLAUDE_CONFIG_DIR': str(EVERYDAY)}


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def refused(fn, *a, **k):
    try:
        fn(*a, **k)
        return None
    except launch.LaunchError as e:
        return str(e)


def same(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


# --------------------------------------------------------------------------------------- fake slots in a temp folder
tmp = Path(tempfile.mkdtemp(prefix='hub-login-'))
slots = []
for n, login in enumerate(['a@x', 'someone-else@x', None, 'd@x'], 1):
    f = tmp / f'account{n}'
    f.mkdir()
    if login:
        (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': login}}), encoding='utf-8')
    slots.append({'id': f'account{n}', 'label': f'Account {n}', 'folder': str(f), 'email': f'{"abcd"[n - 1]}@x'})
registry = tmp / 'accounts.json'
registry.write_text(json.dumps({'slots': slots}), encoding='utf-8')
st = server.status(registry=registry)
states = {s['id']: s['login_state'] for s in st['slots']}
check('fake slots: ok, WRONG LOGIN, not logged in, ok',
      states == {'account1': 'ok', 'account2': 'WRONG LOGIN', 'account3': 'not logged in', 'account4': 'ok'}, states)
before = {p: p.read_bytes() for p in tmp.rglob('*') if p.is_file()}

# ------------------------------------------------------------------ 1. a slot whose login is not ok is never started
for aid, why in (('account2', 'WRONG LOGIN'), ('account3', 'not logged in')):
    err = refused(launch.build, {'account': aid, 'folder': str(tmp)}, st)
    check(f'launch refuses {aid} picked by hand: {why}', err is not None and why.lower() in err.lower(), err)
unknown = dict(st, slots=[dict(s, login_state=None) if s['id'] == 'account1' else s for s in st['slots']])
check('launch refuses a slot whose login state is unknown', refused(launch.build, {'account': 'account1'}, unknown) is not None)
check('launch starts a slot whose login is ok', refused(launch.build, {'account': 'account1', 'folder': str(tmp)}, st) is None)
o = launch.options(st)
acc = {a['id']: a for a in o['accounts']}
check('options: each account says if it can start, why not, and the email to log in with',
      acc['account1']['startable'] and not acc['account2']['startable'] and not acc['account3']['startable']
      and 'WRONG LOGIN' in acc['account2']['reason'] and acc['account2']['email'] == 'b@x'
      and acc['account2']['login_hint'] == 'log in as b@x', acc)

# --------------------------------------------------------------------------- 2. Log in: a tab on the slot folder
lg = launch.login_build({'account': 'account2'}, st)
check('log in: the tab title names the slot and its registry email', 'b@x' in lg['name'] and 'Account 2' in lg['name'],
      lg['name'])
check('log in: CLAUDE_CONFIG_DIR is the slot folder, for that tab only',
      same(lg['env']['CLAUDE_CONFIG_DIR'], slots[1]['folder']) and os.environ.get('CLAUDE_CONFIG_DIR') != slots[1]['folder'],
      lg['env'].get('CLAUDE_CONFIG_DIR'))
cmd = lg['argv'][-1]
check('log in: runs claude and tells the owner to type /login with that email; never runs /login or /logout itself',
      '& claude' in cmd and 'b@x' in cmd and '/login' in cmd and "claude '/login'" not in cmd and '/logout' not in cmd
      and '-p' not in lg['claude_args'], cmd)
check('log in: works for a not-logged-in slot too', refused(launch.login_build, {'account': 'account3'}, st) is None)
check('log in: an unknown slot is refused', refused(launch.login_build, {'account': 'account9'}, st) is not None)

# --------------------------------------------- 3. guard: every env of every slot is that slot's folder, nothing leaks
real = server.status()


def envs(status):
    """Every launch env (every profile) and every log-in env of every slot of this status (login forced ok so the
    launch env is built for every slot: the guard checks the env, item 1 checks the refusal)."""
    ok = dict(status, slots=[dict(s, login_state='ok') for s in status['slots']])
    for s in ok['slots']:
        for p in launch.load_profiles()['profiles']:
            yield s, f'launch {p["id"]}', launch.build({'account': s['id'], 'profile': p['id'], 'folder': str(tmp)}, ok,
                                                       run_dir=tmp / 'runs')
        yield s, 'log in', launch.login_build({'account': s['id']}, ok)


saved = {k: os.environ.get(k) for k in MARKERS}
os.environ.update(MARKERS)
try:
    built = list(envs(real)) + list(envs(st))
finally:
    for k, v in saved.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
bad = []
for s, what, b in built:
    e = b['env']
    cd = e.get('CLAUDE_CONFIG_DIR') or ''
    if not cd or not same(cd, s['folder']) or same(cd, EVERYDAY):
        bad.append((s['id'], what, 'CLAUDE_CONFIG_DIR', cd))
    leaked = [k for k in e if k.upper() != 'CLAUDE_CONFIG_DIR' and (k.upper() == 'CLAUDECODE' or k.upper().startswith(
        ('CLAUDE_CODE_', 'CLAUDE_PID', 'AI_AGENT'))) and e[k] == MARKERS.get(k)]
    if leaked:
        bad.append((s['id'], what, 'leaked', leaked))
    inside = [a for a in b['claude_args'] if str(EVERYDAY).lower() in str(a).replace('/', '\\').lower()]
    if inside:
        bad.append((s['id'], what, 'reads the everyday folder', inside))
check(f'guard: {len(built)} envs (every profile + log in, {len(real["slots"])} real + {len(st["slots"])} fake slots): '
      'CLAUDE_CONFIG_DIR = the slot folder, no marker, nothing read from the everyday ~/.claude',
      built and not bad and len(real['slots']) >= 3, bad)
check('guard: the real registry has no slot on the everyday folder',
      not [s for s in real['slots'] if same(s['folder'], EVERYDAY)], [s['folder'] for s in real['slots']])
for folder, why in ((str(EVERYDAY), 'the everyday folder'), ('', 'an empty folder'), ('relative/x', 'a relative folder')):
    evil = {'slots': [{'id': 'x', 'label': 'X', 'folder': folder, 'email': 'a@x', 'login_state': 'ok'}]}
    check(f'guard: a slot on {why} is refused for launch and log in',
          refused(launch.build, {'account': 'x', 'folder': str(tmp)}, evil) is not None
          and refused(launch.login_build, {'account': 'x'}, evil) is not None)

# ------------------------------------------------------------------------------------------- the hub endpoint
opened = []
launch.agent_term_open = lambda name, argv, cwd, env: (opened.append((name, argv, cwd, env)) or ('5', ''))
launch.LOG = tmp / 'launch.log'
real_status = server.status
server.status = lambda now=None, registry=registry: real_status(now, registry)
hub = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=hub.serve_forever, daemon=True).start()
port = hub.server_address[1]


def call(path, method, body=None, headers=None):
    h = {'Content-Type': 'application/json'}
    h.update(headers or {})
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method=method, headers=h,
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'null')


code, r = call('/api/launch', 'POST', {'account': 'account2', 'folder': str(tmp)})
check('POST /api/launch on a WRONG LOGIN slot: 400 with the reason, nothing opens',
      code == 400 and 'WRONG LOGIN' in (r or {}).get('error', '') and not opened, (code, r))
code, r = call('/api/login', 'POST', {'account': 'account2'}, {'Origin': f'http://127.0.0.1:{port}'})
check('POST /api/login: opens one tab on the slot folder, says the email',
      code == 200 and r.get('tab') == '5' and r.get('email') == 'b@x' and len(opened) == 1
      and same(opened[0][3]['CLAUDE_CONFIG_DIR'], slots[1]['folder']), (code, r))
n = len(opened)
for headers, why in (({'Host': 'evil.example:80'}, 'a foreign Host'), ({'Origin': 'http://evil.example'}, 'a foreign Origin'),
                     ({'Content-Type': 'text/plain'}, 'no JSON content type')):
    code, _ = call('/api/login', 'POST', {'account': 'account2'}, headers)
    check(f'POST /api/login refused for {why}', code in (403, 415) and len(opened) == n, code)
code, _ = call('/api/login', 'POST', {'account': 'account9'})
check('POST /api/login: an unknown slot is a 400', code == 400 and len(opened) == n, code)
hub.shutdown()

after = {p: p.read_bytes() for p in tmp.rglob('*') if p.is_file() and p.parent.name != 'runs' and p.name != 'launch.log'
         and 'runs' not in p.parts}
check('no account folder was written', after == before, sorted(set(map(str, after)) ^ set(map(str, before))))

print(f'hub login tests: {fails} failed')
sys.exit(1 if fails else 0)
