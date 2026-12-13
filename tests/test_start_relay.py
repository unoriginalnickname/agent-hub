"""TASK-706 part 2, hub side (AGENT-TABS-SPEC 1.9, 2.7; owner 4 Dec 2026: "if nested agents were the reason, make sure
no amount of nested agents will cause the issue"): an agent at its context limit starts the agent that takes its place
with `start.py -Relay`, at any depth, for a chain of any length.
A PRIVATE terminal server (own folder, own port; never the owner's) from AGENT_TERM_TOOLS (default
F:/development/tools). The hub is a fake HTTP server that runs the real launch.launch, but opens a fake claude tab; the
account trust writes of start.py are stubbed. Every relay is the command the agent's OWN first message gives it (the
finish block), so the text and the mechanism are tested together.
Cases:
  chain    for every start depth (top-level agent, child, grandchild = the limit) x chain length 1..6: every successor
           is started, stands where the first one stood (same parent, same level), is told how to relay in its turn
           under its own name, and its report reaches the live parent (or the owner), never a handed-off tab; the last
           one then starts no successor: one report
  limits   start.refused never refuses a relay for depth (levels 0..6) or for 5 running children; a start that is not a
           relay stays refused past level 2 and past 5 running children, and the refusal names -Relay
  misuse   no second successor from a handed-off tab; no -Relay outside a tab or without -Message; a relay the hub
           cannot start hands nothing off
  py -3 tests/test_start_relay.py
"""
import contextlib
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
TOOLS = os.environ.get('AGENT_TERM_TOOLS', 'F:/development/tools')
sys.path.insert(0, str(HUB))
sys.path.append(TOOLS)   # after the hub (own backlog.py)

fails = 0
py = sys.executable
WAIT_S = 4
DEPTHS, LENGTHS = (0, 1, 2), (1, 2, 3, 4, 5, 6)
WHO = {0: 'top', 1: 'child', 2: 'grandchild'}


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'\n    got: {got}'), flush=True)
    fails += 0 if ok else 1


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait(fn, s=15):
    t0 = time.time()
    while time.time() - t0 < s:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    return fn()


work, port = Path(tempfile.mkdtemp(prefix='hub-start-relay-')), free_port()
os.environ.update(AGENT_TERM_DIR=str(work), AGENT_TERM_PORT=str(port), HUB_AGENT_TERM=str(Path(TOOLS) / 'agent_term.py'),
                  AGENT_TERM_HANDOFF_WAIT_S=str(WAIT_S), AGENT_TERM_DEAD_S='600', AGENT_TERM_DONE_S='600')
for k in ('AGENT_TERM_TAB', 'AGENT_TERM_SERVER'):
    os.environ.pop(k, None)
import agent_term as at  # noqa: E402
import launch  # noqa: E402
import start  # noqa: E402

FAKE = work / 'fake_claude.py'
# a claude's listener (agent_term_hook.py listen) is how reports and sends reach a tab (13 Dec 2026); nothing is typed
sys.path.insert(0, str(Path(TOOLS) / 'tests'))
import fake_parent  # noqa: E402
FAKE.write_text(fake_parent.claude_script(), encoding='utf-8')
acc = work / 'account'
acc.mkdir()
STATUS = {'slots': [{'id': 'account1', 'label': 'one', 'login_state': 'ok', 'folder': str(acc)}]}
launch.RUNS = work / 'runs'
start.trust_everywhere = lambda *a, **k: []   # never the real accounts in a test
MESSAGES, NAMES, LAUNCHED = {}, {}, []   # by tab id: the first message and name the hub gave it
RELAYS = []   # the tabs the hub opened as a relay
ok, why = at.ensure_server(work, port)
assert ok, why
SID = '%s:%s' % (port, (at._state(work) or {}).get('pid'))


def call(path, body=None):
    return at._call(path, body, folder=work, port=port)


def tabs():
    return {t['id']: t for t in call('/api/tabs')}


def tab(tid):
    return tabs().get(tid, {})


def level(tid):
    all_, n, p = tabs(), 0, str(tab(tid).get('parent') or '')
    while p and n < 50:
        n, p = n + 1, str(all_.get(p, {}).get('parent') or '')
    return n


def text(tid):
    try:
        return call(f'/api/text?id={tid}').get('text') or ''
    except Exception:   # noqa: BLE001
        return ''


def raw_tab(name, under=''):
    tid = call('/api/open', {'name': name, 'argv': [py, str(FAKE)], 'cwd': str(work), 'parent': under,
                             'parent_server': SID if under else '', 'agent': True})['id']
    wait(lambda: 'tab ready' in text(tid), 15)
    return tid


def opener(name, argv, cwd, env, parent='', parent_server='', agent=False, relay=False):
    """What launch.launch opens instead of claude: a fake tab, under the parent the hub was sent. relay goes on to the
    terminal server, as launch.agent_term_open sends it."""
    tid = call('/api/open', {'name': name, 'argv': [py, str(FAKE)], 'cwd': str(work), 'parent': parent,
                             'parent_server': parent_server, 'agent': agent, 'relay': relay})['id']
    if relay:
        RELAYS.append(tid)
    MESSAGES[tid], NAMES[tid] = env.get('HUB_PROMPT') or '', name
    LAUNCHED.append(tid)
    wait(lambda: 'tab ready' in text(tid), 15)
    return tid, ''


class FakeHub(BaseHTTPRequestHandler):
    refuse = False   # the hub answers 400: nothing is started

    def do_POST(self):  # noqa: N802
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        try:
            if FakeHub.refuse:
                raise launch.LaunchError('no account')
            code, out = 200, launch.launch(req, STATUS, opener=opener, log=work / 'launch.log')
        except Exception as e:  # noqa: BLE001
            code, out = 400, {'error': str(e)}
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


hs = ThreadingHTTPServer(('127.0.0.1', 0), FakeHub)
threading.Thread(target=hs.serve_forever, daemon=True).start()
HP = str(hs.server_address[1])


def run_start(me, args):
    """start.main as the agent in tab me runs it ('' = outside a tab), against the fake hub only. (code, output, new
    tab id or '')."""
    if me:
        os.environ.update(AGENT_TERM_TAB=me, AGENT_TERM_SERVER=SID)
    n, out = len(LAUNCHED), StringIO()
    try:
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            try:
                code = start.main(list(args) + ['-Port', HP])
            except SystemExit as e:
                code = e.code
    finally:
        os.environ.pop('AGENT_TERM_TAB', None), os.environ.pop('AGENT_TERM_SERVER', None)
    return code, out.getvalue(), (LAUNCHED[-1] if len(LAUNCHED) > n else '')


def button(message):
    """The hub's Start button: a top-level agent."""
    return launch.launch({'folder': str(work), 'account': 'account1', 'message': message}, STATUS, opener=opener,
                         log=work / 'launch.log')['tab']


def child(me):
    code, out, tid = run_start(me, ['-Folder', str(work), '-Message', 'a job'])
    assert code == 0 and tid, out
    return tid


def relay_command(tid):
    """The relay command the finish block in tab tid's first message gives it, or None."""
    for line in MESSAGES.get(tid, '').split('\n'):
        if line.startswith('py -3 ') and 'start.py' in line and ' -Relay' in line:
            return shlex.split(line)
    return None


def relay(tid):
    """The agent in tab tid runs its relay command, with its own words for -Message. (code, output, successor)."""
    cmd = relay_command(tid)
    job = 'Continue the job; the notes are on the card. Report with agent_report.py -Done.'
    if cmd is None:   # no relay command in its message: the one the docs give (the check on the text fails anyway)
        return run_start(tid, ['-Relay', '-Folder', str(work), '-Message', job])
    args = cmd[3:]
    args[args.index('-Message') + 1] = job
    return run_start(tid, args)


def typed(tid):
    f = work / f'typed-{tid}.txt'
    return f.read_text(encoding='utf-8', errors='replace') if f.exists() else ''


def reports(to, about):
    if not to:
        return [n['text'].split('\n')[0] for n in call('/api/needs') if n['tab'] == about]
    return [ln for ln in typed(to).splitlines() if f'[child {about} ' in ln]


def hook(tid, message):
    env = dict(os.environ, AGENT_TERM_TAB=tid, AGENT_TERM_SERVER=SID)
    return subprocess.run([py, str(Path(TOOLS) / 'agent_term_hook.py')],
                          input=json.dumps({'hook_event_name': 'Stop', 'session_id': '',
                                            'last_assistant_message': message}),
                          capture_output=True, text=True, env=env, timeout=30).returncode


def refused(tid, **kw):
    try:
        return start.refused(tid, SID, **kw)
    except TypeError as e:
        return f'start.refused knows no relay: {e}'


def close_all():
    for tid, t in tabs().items():
        if t.get('alive'):
            call('/api/close', {'id': tid, 'by': t.get('parent') or 'cli'})
    wait(lambda: not any(t.get('alive') for t in tabs().values()), 30)


try:
    # ---- the text
    A = button('Do the job.')
    msg, cmd = MESSAGES[A], relay_command(A)
    check('text: the finish block gives the relay command (start.py -Relay)', cmd is not None, msg)
    check('text: the command names a start.py that exists, with the agent\'s folder and profile', bool(cmd) and
          Path(cmd[2]).is_file() and cmd[cmd.index('-Folder') + 1].replace('\\', '/') == str(work).replace('\\', '/')
          and '-Profile' in cmd and '-Message' in cmd, cmd)
    check('text: the block still ends the hand-off with the hand-off line, and quoting it is not saying it',
          'with the line:\nHANDOFF: context limit' in msg and not at.said_handoff(msg), msg)
    code, out, s = run_start('', ['-Folder', str(work), '-Model', 'opus', '-Effort', 'high', '-Message', 'x'])
    cmd = relay_command(s)
    check('text: a sized agent\'s successor is sized the same (-Model / -Effort in its command)', bool(cmd) and
          '-Model' in cmd and cmd[cmd.index('-Model') + 1] == 'opus' and cmd[cmd.index('-Effort') + 1] == 'high',
          cmd or out)
    close_all()

    # ---- chain: every depth x every length
    tails = []
    for depth in DEPTHS:
        for length in LENGTHS:
            label = f'chain: {WHO[depth]}, {length} relay(s)'
            up = []
            for _ in range(depth):
                up.append(child(up[-1]) if up else button('lead'))
            live = up[-1] if up else ''
            a = child(live) if live else button('the long job')
            chain, wrong_start, wrong_place, wrong_text, wrong_report, wrong_dead = [a], [], [], [], [], []
            for i in range(1, length + 1):
                code, out, s = relay(chain[-1])
                if code != 0 or not s:
                    wrong_start.append(f'relay {i} from tab {chain[-1]} (level {level(chain[-1])}): exit {code}: '
                                       f'{out.strip()[-300:]}')
                    break
                chain.append(s)
                t = tab(s)
                if t.get('parent') != live or level(s) != depth:
                    wrong_place.append(f'successor {i} (tab {s}): parent {t.get("parent")!r} level {level(s)}, wanted '
                                       f'{live!r} level {depth}')
                if relay_command(s) is None or f'AGENT {NAMES[s]}: END' not in MESSAGES[s]:
                    wrong_text.append(f'successor {i} (tab {s}): {MESSAGES[s]!r}')
                hook(s, f'Working on step {i}; a test run is going in the background.')
                if not wait(lambda: reports(live, s), 8):
                    wrong_report.append(f'successor {i} (tab {s}): nothing reached {live or "the owner"}')
                wrong_dead += [f'about tab {s} -> handed-off tab {x}' for x in chain[:-1] if reports(x, s)]
            built = len(chain) - 1 == length
            check(f'{label}: every relay starts its successor', built, '\n    '.join(wrong_start))
            check(f'{label}: every successor, and no other start, arrives at the opener as a relay',
                  built and [t for t in up + chain if t in RELAYS] == chain[1:],
                  f'opened as a relay: {[t for t in up + chain if t in RELAYS]}, successors: {chain[1:]}')
            check(f'{label}: every successor stands where the first stood (same parent, same level)',
                  built and not wrong_place, '\n    '.join(wrong_place))
            check(f'{label}: every successor is told how to relay, under its own name', built and not wrong_text,
                  '\n    '.join(wrong_text)[:600])
            check(f'{label}: every successor\'s report reaches {"the live parent" if live else "the owner"}, none a '
                  f'handed-off tab', built and not wrong_report and not wrong_dead,
                  '\n    '.join(wrong_report + wrong_dead))
            tail = chain[-1]
            code, out, new = run_start(tail, ['-Folder', str(work), '-Message', 'a helper'])
            if depth == 2:
                check(f'{label}: a start that is not a relay stays refused at the limit, naming -Relay',
                      built and code == 1 and not new and 'level' in out and '-Relay' in out, (code, new, out))
            else:
                check(f'{label}: the successor may start a child, as the first one could', built and code == 0 and new,
                      (code, out))
                if new:
                    call('/api/close', {'id': new, 'by': tail})
            tails.append((label, chain, live, built, len(reports(live, tail))))
    # the silent stop: each tail waits and now ends a turn no one typed with the hand-off line, starting no successor
    for _, chain, _live, _b, _n in tails:
        hook(chain[-1], 'Context is nearly full; my notes are on the card.\nHANDOFF: context limit')
    time.sleep(WAIT_S + 5)
    for label, chain, live, built, before in tails:
        got = reports(live, chain[-1])
        check(f'{label}: then no successor: exactly one report, saying so',
              built and len(got) == before + 1 and 'NO NEXT AGENT STARTED' in got[-1], str(got))
    close_all()

    # ---- limits
    line, deeper = [raw_tab('deep-0')], []
    for n in range(1, 7):
        line.append(raw_tab(f'deep-{n}', line[-1]))
    for n, t in enumerate(line):
        why = refused(t, relay=True)
        if why:
            deeper.append(f'level {n}: {why}')
    check('limits: a relay is refused at no depth (levels 0..6)', not deeper, '\n    '.join(deeper))
    check('limits: a start that is not a relay is allowed below the limit and refused from it',
          [bool(refused(t)) for t in line] == [False, False, True, True, True, True, True],
          [refused(t)[:60] for t in line])
    lead = raw_tab('busy-lead')
    busy = raw_tab('busy', lead)
    kids = [raw_tab(f'busy-kid-{n}', busy) for n in range(5)]
    why = refused(busy)
    check('limits: 5 running children: a 6th start that is not a relay is refused', '5' in why, why)
    code, out, s = relay(busy)
    check('limits: with 5 running children a relay still goes, in this tab\'s place', code == 0 and s and
          tab(s).get('parent') == lead, (code, out, tab(s) if s else ''))

    # ---- misuse
    n = len(LAUNCHED)
    code, out, s = relay(busy)
    check('misuse: a handed-off tab gets no second successor', code == 1 and len(LAUNCHED) == n and
          'handed off' in out, (code, out))
    code, out, s = run_start('', ['-Relay', '-Message', 'x'])
    check('misuse: -Relay outside a tab is refused, nothing started', code == 1 and not s and 'tab' in out, (code, out))
    solo = raw_tab('solo', lead)
    code, out, s = run_start(solo, ['-Relay'])
    check('misuse: -Relay with no -Message is refused, nothing started', code == 1 and not s and '-Message' in out,
          (code, out))
    FakeHub.refuse = True
    code, out, s = run_start(solo, ['-Relay', '-Message', 'x'])
    FakeHub.refuse = False
    check('misuse: a relay the hub cannot start hands nothing off', code == 1 and not s and
          tab(solo).get('state') == 'running' and not reports(lead, solo), (code, out, tab(solo)))
finally:
    hs.shutdown()
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])

print(f'hub start relay tests: {fails} failed')
sys.exit(1 if fails else 0)
