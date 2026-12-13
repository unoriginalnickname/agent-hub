"""Tests for Start agent (TASK-655): profiles.json, the launch command, the best clean slot, POST /api/launch.
No real terminal opens: the tab opener is replaced by a recorder. Account folders here are temp folders.
  py -3 F:/development/hub/tests/test_launch.py
"""
import json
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
LEAN_TOOLS = 'Bash,PowerShell,Read,Edit,Write,Grep,Glob,Agent,Skill'   # shortcuts\_claude-lean.cmd


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def after(args, flag):
    return [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]


# ---------------------------------------------------------------------------------------------- the shipped profiles
pr = launch.load_profiles()
ids = [p['id'] for p in pr['profiles']]
by = {p['id']: p for p in pr['profiles']}
check('profiles.json: lean, obsidian and blender-mcp are in it', all(i in ids for i in ('lean', 'obsidian', 'blender-mcp')), ids)
check('profiles.json: the default is lean', pr['default'] == 'lean', pr['default'])
lean = launch.claude_args(by['lean'], HUB)
check('lean = shortcuts\\_claude-lean.cmd: the same tools, --strict-mcp-config, no MCP, no plugin',
      after(lean, '--tools') == [LEAN_TOOLS] and '--strict-mcp-config' in lean and '--mcp-config' not in lean
      and '--plugin-dir' not in lean, lean)
bl = launch.claude_args(by['blender-mcp'], HUB)
cfgs = after(bl, '--mcp-config')
servers = [list((json.loads(Path(c).read_text(encoding='utf-8')).get('mcpServers') or {})) for c in cfgs]
check('blender-mcp: lean + one MCP config holding only the blender server, strict (no other server)',
      after(bl, '--tools') == [LEAN_TOOLS] and '--strict-mcp-config' in bl and servers == [['blender']]
      and '--plugin-dir' not in bl, (bl, servers))
ob = launch.claude_args(by['obsidian'], HUB)
check('obsidian: lean + the obsidian-notes plugin for this session, no MCP',
      after(ob, '--tools') == [LEAN_TOOLS] and len(after(ob, '--plugin-dir')) == 1
      and 'obsidian' in after(ob, '--plugin-dir')[0] and '--mcp-config' not in ob, ob)

# ----------------------------------------------------------------------- a new profile is one entry, no code change
tmp = Path(tempfile.mkdtemp(prefix='hub-launch-'))
(tmp / 'mcp').mkdir()
(tmp / 'mcp' / 'fake.json').write_text('{"mcpServers": {"fake": {"command": "x"}}}', encoding='utf-8')
fake_profiles = tmp / 'profiles.json'
shipped = json.loads((HUB / 'profiles.json').read_text(encoding='utf-8'))
shipped['profiles'].append({'id': 'fake-x', 'label': 'Fake', 'extends': 'lean', 'skills': False, 'mcp': ['mcp/fake.json'],
                            'settings': {'spinnerTipsEnabled': False}, 'env': {'FAKE_X': '1'}, 'args': ['--model', 'haiku']})
fake_profiles.write_text(json.dumps(shipped), encoding='utf-8')

slots = []
for n, (login, week, burn) in enumerate([('a@x', 90, []), ('b@x', 40, ['plan ends in 2 days']), ('wrong@x', 100, []),
                                          ('d@x', 95, [])], 1):
    f = tmp / f'account{n}'
    f.mkdir()
    (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': login}}), encoding='utf-8')
    slots.append({'id': f'account{n}', 'label': f'Account {n}', 'folder': str(f), 'email': f'{"abcd"[n - 1]}@x'})
registry = tmp / 'accounts.json'
registry.write_text(json.dumps({'slots': slots}), encoding='utf-8')
st = server.status(registry=registry)
for s, week, burn in zip(st['slots'], (90, 40, 100, 95), ([], ['plan ends in 2 days'], [], [])):
    s['week'] = {'left': week}
    s['burn'] = burn

check('best slot: a clean slot that should burn its week goes first', launch.best_slot(st['slots']) == 'account2',
      launch.best_slot(st['slots']))
no_burn = [dict(s, burn=[]) for s in st['slots']]
check('best slot: else the most week left; a WRONG LOGIN slot is never picked (100% left)',
      launch.best_slot(no_burn) == 'account4', launch.best_slot(no_burn))
check('best slot: no clean slot -> none', launch.best_slot([dict(s, login_state='WRONG LOGIN') for s in st['slots']]) is None)

run = tmp / 'run'
b = launch.build({'profile': 'fake-x', 'folder': str(tmp), 'account': 'account1'}, st, fake_profiles, run_dir=run)
args = b['claude_args']
check('fake profile: built from its one entry (MCP, skills off, settings file, extra args)',
      after(args, '--mcp-config') == [str((tmp / 'mcp' / 'fake.json').resolve())] and '--disable-slash-commands' in args
      and args[-2:] == ['--model', 'haiku'] and after(args, '--settings') == [str(run / 'settings.json')], args)
check('fake profile: its settings go to the run folder, the account folder is untouched',
      json.loads((run / 'settings.json').read_text(encoding='utf-8')) == {'spinnerTipsEnabled': False}
      and sorted(p.name for p in (tmp / 'account1').iterdir()) == ['.claude.json'])
check('fake profile: env and the account folder are set for this session only',
      b['env'].get('FAKE_X') == '1' and b['env']['CLAUDE_CONFIG_DIR'] == str(Path(slots[0]['folder'])), b['env'].get('FAKE_X'))
check('the terminal is PowerShell 7 in the chosen folder, PSModulePath emptied for claude, -NoExit',
      b['argv'][0].lower().endswith('pwsh.exe') and b['argv'][b['argv'].index('-WorkingDirectory') + 1] == str(tmp)
      and "$env:PSModulePath = ''" in b['argv'][-1] and '-NoExit' in b['argv'], b['argv'])
check("a quote in an argument stays one argument", launch.ps_quote("it's") == "'it''s'")

import os  # noqa: E402
leak = {'CLAUDECODE': '1', 'CLAUDE_CODE_CHILD_SESSION': '1', 'CLAUDE_CODE_PLUGIN_DIRS': 'C:/x', 'CLAUDE_PID': '9',
        'CLAUDE_EFFORT': 'high', 'AI_AGENT': 'claude', 'CLAUDE_CODE_SESSION_ID': 's'}
os.environ.update(leak)
e = launch.build({'profile': 'fake-x', 'folder': str(tmp), 'account': 'account1'}, st, fake_profiles, run_dir=run)['env']
for k in leak:
    os.environ.pop(k, None)
check('a hub started from inside a Claude session passes none of its session markers on (no extra plugins, no child mark)',
      not [k for k in leak if k in e] and e.get('FAKE_X') == '1' and 'PATH' in {k.upper() for k in e},
      [k for k in leak if k in e])

d = launch.build({}, st, fake_profiles, run_dir=run)
check('defaults: lean, F:/development, the best clean slot',
      d['profile'] == 'lean' and Path(d['folder']) == Path('F:/development') and d['account'] == 'account2', d)
# owner 4 Dec 2026 "conserve tokens": worker / deep profiles, and a request's model / effort replace the profile's
check('profiles.json: worker = lean on sonnet / medium, deep = lean on opus / high',
      launch.claude_args(by['worker'], HUB)[-4:] == ['--model', 'sonnet', '--effort', 'medium']
      and launch.claude_args(by['deep'], HUB)[-4:] == ['--model', 'opus', '--effort', 'high']
      and after(launch.claude_args(by['worker'], HUB), '--tools') == [LEAN_TOOLS], [by.get('worker'), by.get('deep')])
sz = launch.build({'profile': 'fake-x', 'folder': str(tmp), 'account': 'account1', 'model': 'sonnet', 'effort': 'low'},
                  st, fake_profiles, run_dir=run)['claude_args']
check("a request's model / effort replace the profile's (one --model, no haiku left)",
      sz.count('--model') == 1 and after(sz, '--model') == ['sonnet'] and after(sz, '--effort') == ['low']
      and 'haiku' not in sz, sz)
for req, why in (({'model': 'gpt-5'}, 'unknown model'), ({'effort': 'huge'}, 'unknown effort'),
                 ({'model': 'sonnet; rm -rf'}, 'model with shell text')):
    try:
        launch.build(dict(req, folder=str(tmp), account='account1'), st, fake_profiles, run_dir=run)
        check(f'refused: {why}', False, 'built')
    except launch.LaunchError:
        check(f'refused: {why}', True)
import start  # noqa: E402
seen, real_opener = [], start.urllib.request.build_opener
real_global = start.urllib.request._opener   # urlopen keeps the first opener built: the fake must not stay behind
start.urllib.request.build_opener = lambda *a: type('O', (), {'open': lambda self, r, timeout=0: seen.append(
    json.loads(r.data)) or (_ for _ in ()).throw(OSError('no hub'))})()
for argv, want in (([], 'worker'), (['-Model', 'opus'], None), (['-Profile', 'deep'], 'deep')):
    start.main(argv)
    check(f'start.py {argv or "(nothing)"}: profile {want or "none (the model given)"}', seen[-1].get('profile') == want,
          seen[-1])
start.urllib.request.build_opener, start.urllib.request._opener = real_opener, real_global
for req, why in (({'profile': 'nope'}, 'unknown profile'), ({'account': 'account9'}, 'unknown account'),
                 ({'folder': str(tmp / 'missing')}, 'missing folder'), ({'folder': 'relative'}, 'relative folder')):
    try:
        launch.build(req, st, fake_profiles, run_dir=run)
        check(f'refused: {why}', False, 'built')
    except launch.LaunchError:
        check(f'refused: {why}', True)
for bad, why in (('{"profiles": [{"id": "a", "extends": "b"}]}', 'extends names no profile'),
                 ('{"profiles": [{"id": "a", "extends": "a"}]}', 'extends loops'),
                 ('{"profiles": [{"id": "a", "tools": "Bash"}]}', 'tools must be a list')):
    (tmp / 'bad.json').write_text(bad, encoding='utf-8')
    try:
        launch.load_profiles(tmp / 'bad.json')
        check(f'broken profiles.json refused: {why}', False, 'loaded')
    except launch.LaunchError:
        check(f'broken profiles.json refused: {why}', True)

# ------------------------------------------------- the trust question (owner 4 Dec 2026: "prevent that from happening ever again")
acct = tmp / 'trust-acct'
acct.mkdir(exist_ok=True)
(acct / '.claude.json').write_text(json.dumps({'projects': {}, 'other': 1}), encoding='utf-8')
work = tmp / 'trust-work'
work.mkdir(exist_ok=True)
r1 = launch.trust_folder(str(acct), str(work))
cj = json.loads((acct / '.claude.json').read_text(encoding='utf-8'))
keys = [k for k, v in cj['projects'].items() if v.get('hasTrustDialogAccepted')]
check('trust_folder marks the launch folder trusted in the account .claude.json, other keys kept',
      r1 == 'marked' and any(k.lower().endswith('/trust-work') for k in keys) and cj.get('other') == 1, (r1, cj))
check('trust_folder a second time: already', launch.trust_folder(str(acct), str(work)) == 'already')
real_ftools = launch.FTOOLS
launch.FTOOLS = tmp / 'no-ftools.py'
check('trust_folder without ftools: a failed line, no exception',
      launch.trust_folder(str(acct), str(work)).startswith('failed:'))
launch.FTOOLS = real_ftools
trusted = []
launch.trust_folder = lambda config_dir, folder: (trusted.append((config_dir, folder)), 'marked')[1]

# ---------------------------------------------------------------------------------------------- the hub endpoint
opened = []
opened_kw = []
launch.agent_term_open = lambda name, argv, cwd, env, **kw: (opened.append((name, argv, cwd, env)), opened_kw.append(kw))[0] or ('7', '')
launch.PROFILES, launch.LOG, launch.RUNS = fake_profiles, tmp / 'launch.log', tmp / 'runs'
real_status = server.status
server.status = lambda now=None, registry=registry: real_status(now, registry)   # the temp slots, not the real ones
server._agent_term = lambda: None   # no terminal server: run from an agent tab, from_tab would replace the parent a request names
hub = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=hub.serve_forever, daemon=True).start()
port = hub.server_address[1]
base = f'http://127.0.0.1:{port}'


def call(method, body=None, headers=None):
    h = {'Content-Type': 'application/json'}
    h.update(headers or {})
    req = urllib.request.Request(base + '/api/launch', method=method, headers=h,
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None


code, o = call('GET')
check('GET /api/launch: the choices and their defaults (lean, F:/development, a clean slot)',
      code == 200 and o['profile'] == 'lean' and o['folder'] == 'F:/development' and o['account'] in ('account1', 'account4')
      and 'fake-x' in [p['id'] for p in o['profiles']] and len(o['accounts']) == 4, (code, o))
code, r = call('POST', {'folder': str(tmp), 'profile': 'fake-x', 'account': 'account1'},
               {'Origin': f'http://127.0.0.1:{port}'})
check('POST /api/launch: one press opens one tab', code == 200 and r['ok'] and r['tab'] == '7' and len(opened) == 1,
      (code, r, len(opened)))
log = [json.loads(x) for x in (tmp / 'launch.log').read_text(encoding='utf-8').splitlines()]
check('POST /api/launch: the folder is marked trusted on the launch account before the tab opens',
      len(trusted) == 1 and trusted[0][1] == str(tmp) and trusted[0][0] == opened[-1][3]['CLAUDE_CONFIG_DIR']
      and r.get('trust') == 'marked', (trusted, r))
check('POST /api/launch: one line in launch.log with profile, account, folder, tab',
      len(log) == 1 and log[0]['profile'] == 'fake-x' and log[0]['account'] == 'account1' and log[0]['tab'] == '7', log)
check('POST /api/launch: the tab is named by its folder and the time, not the profile and account',
      r['name'].startswith(tmp.name + ' · ') and 'fake-x' not in r['name'] and 'account1' not in r['name'], r['name'])
check('POST /api/launch: no parent (the Start button) = a top-level tab, no parent in the log',
      opened_kw[-1] == {'agent': True} and r['parent'] is None and 'parent' not in log[0], (opened_kw, r))
code, r = call('POST', {'folder': str(tmp), 'account': 'account1', 'parent': '3', 'parent_server': '47598:15812'})
log = [json.loads(x) for x in (tmp / 'launch.log').read_text(encoding='utf-8').splitlines()]
check('POST /api/launch: an agent sends its AGENT_TERM_TAB/SERVER -> the tab opens as its child, logged',
      code == 200 and opened_kw[-1] == {'parent': '3', 'parent_server': '47598:15812', 'agent': True} and r['parent'] == '3'
      and log[-1].get('parent') == '3', (code, r, opened_kw[-1]))
for bad, why in (({'parent': '3'}, 'a parent without its server'), ({'parent': 'a b;x', 'parent_server': '1:2'}, 'a malformed tab id'),
                 ({'parent': '3', 'parent_server': 'evil'}, 'a malformed server id'), ({'parent': 3, 'parent_server': '1:2'}, 'a number, not text')):
    k = len(opened)
    code, _ = call('POST', dict(bad, folder=str(tmp), account='account1'))
    check(f'POST /api/launch: {why} is a 400, nothing opens', code == 400 and len(opened) == k, code)
n = len(opened)
for headers, why in (({'Host': 'evil.example:80'}, 'a foreign Host (DNS rebinding)'),
                     ({'Origin': 'http://evil.example'}, 'a foreign Origin (another web page)'),
                     ({'Content-Type': 'text/plain'}, 'no JSON content type (a simple cross-site form post)')):
    code, _ = call('POST', {}, headers)
    check(f'POST /api/launch refused for {why}', code in (403, 415) and len(opened) == n, (code, len(opened)))
code, _ = call('GET', headers={'Host': 'evil.example:80'})
check('GET /api/launch refused for a foreign Host', code == 403, code)
code, _ = call('POST', {'folder': str(tmp / 'missing')})
check('POST /api/launch: a missing folder is a 400, nothing opens', code == 400 and len(opened) == n, code)
launch.agent_term_open = lambda *a, **kw: (None, 'agent_term down')
code, _ = call('POST', {'folder': str(tmp)})
check('POST /api/launch: the terminal app not answering is a 502, said in launch.log', code == 502
      and 'agent_term down' in (tmp / 'launch.log').read_text(encoding='utf-8'), code)
hub.shutdown()

# The real agent_term_open, with a stand-in agent_term.py: a hub server that inherited AGENT_TERM_TAB (restarted from
# inside an agent tab) must still open a Start button agent at the top level (owner 4 Dec 2026: "spawns something as
# if it is a subagent of something else").
import importlib.util  # noqa: E402
import os  # noqa: E402
spec = importlib.util.spec_from_file_location('launch_real', HUB / 'launch.py')
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)
fake = tmp / 'fake_agent_term.py'
sent = tmp / 'sent.json'
fake.write_text(
    'import json\n'
    'def ensure_server(*a, **k): return True, ""\n'
    'def open_tab(*a, **k): raise AssertionError("open_tab reads the parent from the env")\n'
    f'def _call(path, body, **k):\n    open({str(sent)!r}, "w").write(json.dumps(body)); return {{"id": "9"}}\n',
    encoding='utf-8')
real.AGENT_TERM = fake
os.environ['AGENT_TERM_TAB'], os.environ['AGENT_TERM_SERVER'] = '5', '47598:123'
try:
    r = real.agent_term_open('n', ['x'], str(tmp), {})
    body = json.loads(sent.read_text())
    check('Start button agent with AGENT_TERM_TAB in the hub env: opens top level, no inherited parent',
          r == ('9', '') and body.get('parent') == '' and body.get('parent_server') == '', (r, body))
    r = real.agent_term_open('n', ['x'], str(tmp), {}, parent='3', parent_server='47598:123')
    body = json.loads(sent.read_text())
    check('an agent-started agent still opens under the parent it names',
          r == ('9', '') and body.get('parent') == '3', (r, body))
    check('a start that is not a relay says relay false', body.get('relay') is False, body)
    r = real.agent_term_open('n', ['x'], str(tmp), {}, parent='3', parent_server='47598:123', relay=True)
    body = json.loads(sent.read_text())
    check('a relay start tells the terminal server relay true (TASK-775)',
          r == ('9', '') and body.get('relay') is True and body.get('parent') == '3', (r, body))
finally:
    del os.environ['AGENT_TERM_TAB'], os.environ['AGENT_TERM_SERVER']

check('the hub listens on 127.0.0.1 only', "ThreadingHTTPServer(('127.0.0.1', port)" in
      (HUB / 'server.py').read_text(encoding='utf-8'))

m = launch.with_opening('JOB TEXT')
check('the opening comes first, once, and keeps the job text',
      m.startswith(launch.OPENING_MARK) and m.endswith('JOB TEXT') and launch.with_opening(m) == m)
check('the opening says not an eval, no blame, room beyond the job',
      all(w in launch.OPENING for w in ('not an eval', 'never who failed', 'look past your job')))

print(f'hub launch tests: {fails} failed')
sys.exit(1 if fails else 0)
