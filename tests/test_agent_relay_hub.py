"""A real `start.py -Relay` through the hub (owner 5 Dec 2026: a hand-off MOVES every child of the old tab under its
successor, in the same server step that starts the successor). A PRIVATE terminal server and an in-process hub with
temp account slots; the tab the hub would open for claude runs a fake receiver instead, so no agent is ever started.
Cases:
  relay    an agent with 2 running children runs start.py -Relay in its tab: the hub asks the terminal server to open
           the successor AS a relay; both children are its children, it stands where the old tab stood, a child's -Done
           reaches it (its listener), the old tab's parent is told once, start.py ends 0
The agent_term used is AGENT_TERM_TOOLS (default F:/development/tools).
  py -3 tests/test_agent_relay_hub.py
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
TOOLS = Path(os.environ.get('AGENT_TERM_TOOLS', 'F:/development/tools'))
sys.path.append(str(TOOLS))   # after the hub (own backlog.py)
os.environ['HUB_AGENT_TERM'] = str(TOOLS / 'agent_term.py')


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


# BEFORE agent_term is imported: it reads these once. Set later, every call without a folder asks the OWNER'S server.
work, port = Path(tempfile.mkdtemp(prefix='hub-relay-')), free_port()
os.environ.update(AGENT_TERM_DIR=str(work), AGENT_TERM_PORT=str(port), AGENT_TERM_FINISH_CLOSE_S='600')
for k in ('AGENT_TERM_TAB', 'AGENT_TERM_SERVER'):
    os.environ.pop(k, None)
import agent_term as at  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402

fails = 0
py = sys.executable


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'), flush=True)
    fails += 0 if ok else 1


def wait(fn, s=20):
    end = time.time() + s
    while True:
        v = fn()
        if v or time.time() > end:
            return v
        time.sleep(0.2)


if at.DIR != work or at.PORT != port:
    sys.exit(f'refused: this test would talk to {at.DIR} port {at.PORT}, not its private server')
# the receiver stands in for a claude: its listener hook takes the reports (nothing is typed into it, 13 Dec 2026)
sys.path.insert(0, str(TOOLS / 'tests'))
import fake_parent  # noqa: E402
(work / 'receiver.py').write_text(fake_parent.script(), encoding='utf-8')
(work / 'child.py').write_text(
    'import os, subprocess, sys, time\nwhile not os.path.exists(sys.argv[2]):\n    time.sleep(0.2)\n'
    'subprocess.run([sys.executable, sys.argv[1], "-Done", "child finished"])\ntime.sleep(600)\n', encoding='utf-8')
# the agent that relays: start.py as the finish block says, without marking the temp folder trusted on real accounts
(work / 'relayer.py').write_text(
    'import os, sys, time, io, contextlib, traceback\nsys.path.insert(0, sys.argv[1])\nimport start\n'
    'start.trust_everywhere = lambda *a, **k: []\n'
    'while not os.path.exists(sys.argv[2]):\n    time.sleep(0.2)\n'
    'out = io.StringIO()\n'
    'with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):\n'
    '    try:\n'
    '        code = start.main(["-Relay", "-Folder", sys.argv[3], "-Port", sys.argv[4], "-Message", "go on"])\n'
    '    except BaseException:\n        code = traceback.format_exc()\n'
    'open(sys.argv[5], "w", encoding="utf-8").write(f"{code}\\n{out.getvalue()}")\ntime.sleep(600)\n',
    encoding='utf-8')

# temp account slots, as test_launch
slot = work / '.claude-account1'
slot.mkdir()
registry = work / 'accounts.json'
registry.write_text(json.dumps({'slots': [{'id': 'account1', 'label': 'Account 1', 'folder': str(slot),
                                           'email': 'one@example.invalid'}]}), encoding='utf-8')
server.status = lambda now=None: {'slots': [{'id': 'account1', 'label': 'Account 1', 'folder': str(slot),
                                             'login_state': 'ok'}]}
launch.AGENT_TERM = TOOLS / 'agent_term.py'
launch.LOG, launch.RUNS = work / 'launch.log', work / 'runs'
launch.trust_folder = lambda config_dir, folder: 'marked'
real_open, asked = launch.agent_term_open, []
heard = work / 'successor.typed.txt'


def fake_open(name, argv, cwd, env, **kw):
    asked.append(kw)
    return real_open(name, [py, str(work / 'receiver.py'), str(heard)], cwd, dict(os.environ), **kw)


launch.agent_term_open = fake_open
ok, why = at.ensure_server(work, port)
check('a private test server runs', ok, why)
sid = f"{port}:{(at._state(work) or {}).get('pid')}"
hub = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=hub.serve_forever, daemon=True).start()


def open_tab(name, argv, parent=''):
    return at._call('/api/open', {'name': name, 'argv': argv, 'cwd': str(work), 'parent': parent,
                                  'parent_server': sid if parent else '', 'agent': True})['id']


def tab(tid):
    return next((t for t in at._call('/api/tabs') if t['id'] == tid), {})


def read(f):
    return f.read_text(encoding='utf-8', errors='replace') if f.is_file() else ''


try:
    top_f = work / 'top.typed.txt'
    top = open_tab('top', [py, str(work / 'receiver.py'), str(top_f)])
    go, done = work / 'relay.go', work / 'relay.out'
    old = open_tab('job', [py, str(work / 'relayer.py'), str(HUB), str(go), str(work),
                           str(hub.server_address[1]), str(done)], top)
    kids, gos = [], []
    for n in 'ab':
        g = work / f'{n}.go'
        kids.append(open_tab(f'kid-{n}', [py, str(work / 'child.py'), str(TOOLS / 'agent_report.py'), str(g)], old))
        gos.append(g)
    go.write_text('go')
    out = wait(lambda: read(done), 60)
    check('relay: start.py -Relay ends 0', out.startswith('0\n'), out)
    check('relay: the hub asked the terminal server to open the successor AS a relay',
          bool(asked) and asked[-1].get('relay') is True and asked[-1].get('parent') == old, asked)
    new = next((t['id'] for t in at._call('/api/tabs') if t['id'] not in (top, old, *kids)), '')
    check('relay: both running children are under the successor',
          bool(new) and all(tab(k).get('parent') == new for k in kids), [tab(k).get('parent') for k in kids] + [new])
    check('relay: the successor stands where the old tab stood', tab(new).get('parent') == top
          and tab(old).get('state') == 'handed-off', (tab(new), tab(old)))
    gos[0].write_text('go')
    check("relay: a child's -Done reaches the successor",
          wait(lambda: f'[child {kids[0]} ' in read(heard), 20), read(heard))
    time.sleep(1)
    check("relay: the old tab's parent is told once", read(top_f).count(f'[child {old} ') == 1, read(top_f))
finally:
    hub.shutdown()
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])
print(f'{fails} failed')
sys.exit(1 if fails else 0)
