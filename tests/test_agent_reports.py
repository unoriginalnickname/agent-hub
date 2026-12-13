"""TASK-690 part B, hub side (AGENT-TABS-SPEC 1.7, 1.9, 4.2, 4.3; card criteria #7 hub end, #10). A PRIVATE terminal
server (own folder, own port; never the owner's) from AGENT_TERM_TOOLS (default F:/development/tools), the hub in-process.
  finish   every start (start.py and the Start button: launch.build) puts the how-to-finish line in the first message:
           agent_report.py -Done / -Ask, AGENT <name>: END, HANDOFF: context limit; a start with no message gets none
  agent    the hub opens every agent tab with "agent": true (a top-level one reports to the owner)
  needs    a top-level agent that dies shows in the hub's Needs you (GET /api/state, kind agent); the hub's
           POST /api/agent-needs-done takes it away (agent_term's /api/needs-done)
  limits   start.py refuses a start past depth 2 below a top-level agent and with 5 running children, saying why; it
           does not call the hub then; within the limits it does
  py -3 tests/test_agent_reports.py
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
TOOLS = os.environ.get('AGENT_TERM_TOOLS', 'F:/development/tools')
sys.path.insert(0, str(HUB))
sys.path.append(TOOLS)   # after the hub (own backlog.py)

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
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


work, port = Path(tempfile.mkdtemp(prefix='hub-agent-reports-')), free_port()
os.environ.update(AGENT_TERM_DIR=str(work), AGENT_TERM_PORT=str(port), HUB_AGENT_TERM=str(Path(TOOLS) / 'agent_term.py'))
for k in ('AGENT_TERM_TAB', 'AGENT_TERM_SERVER'):
    os.environ.pop(k, None)
import agent_term as at  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402
import start  # noqa: E402

# ---- finish (#10, 1.7)
acc = Path(tempfile.mkdtemp(prefix='hub-acc-'))
status = {'slots': [{'id': 'account1', 'label': 'one', 'login_state': 'ok', 'folder': str(acc)}]}
b = launch.build({'folder': str(work), 'account': 'account1', 'message': 'Do the job.'}, status, run_dir=work / 'run')
msg = b['message'] or ''
check('finish: the first message keeps the job, after the opening', msg.startswith(launch.with_opening('Do the job.')), msg)
check('finish: it says how to finish (agent_report.py -Done / -Ask)',
      'agent_report.py -Done' in msg and 'agent_report.py -Ask' in msg, msg)
check('finish: it gives the end lines (AGENT <name>: END, HANDOFF: context limit)',
      f"AGENT {b['name']}: END" in msg and 'HANDOFF: context limit' in msg, msg)
check('finish: the message claude gets is that one', b['env'].get('HUB_PROMPT') == msg, b['env'].get('HUB_PROMPT'))
b0 = launch.build({'folder': str(work), 'account': 'account1'}, status, run_dir=work / 'run0')
check('finish: a start with no message gets no prompt', not b0['message'] and 'HUB_PROMPT' not in b0['env'], b0['message'])
# TASK-782: this test process plays an agent tab whose own start variables are set; a start from it must not pass them on
os.environ.update(HUB_PROMPT='PARENT PROMPT', HUB_CARD='999', HUB_HANDOFF='parent-handoff')
try:
    bl = launch.build({'folder': str(work), 'account': 'account1'}, status, run_dir=work / 'runleak')
    check("leak: a start with no message gets none of the parent tab's HUB_PROMPT / HUB_CARD / HUB_HANDOFF",
          not any(k in bl['env'] for k in ('HUB_PROMPT', 'HUB_CARD', 'HUB_HANDOFF')) and not bl['message'],
          {k: v for k, v in bl['env'].items() if k.startswith('HUB_')})
    bm = launch.build({'folder': str(work), 'account': 'account1', 'message': 'Mine.'}, status, run_dir=work / 'runleak2')
    check("leak: a start with a message carries its own prompt, not the parent's",
          bm['env'].get('HUB_PROMPT', '').startswith(launch.with_opening('Mine.')) and 'HUB_CARD' not in bm['env'], bm['env'].get('HUB_PROMPT'))
finally:
    for k in ('HUB_PROMPT', 'HUB_CARD', 'HUB_HANDOFF'):
        os.environ.pop(k, None)

# ---- agent (#7, 4.3)
kws = []
r = launch.launch({'folder': str(work), 'account': 'account1'}, status,
                  opener=lambda *a, **kw: (kws.append(kw), ('5', ''))[1], log=work / 'launch.log')
check('agent: a Start-button launch opens the tab as an agent', kws and kws[-1].get('agent') is True, kws)
ok, why = at.ensure_server(work, port)
check('a private test server runs', ok, why)
sid = '%s:%s' % (port, (at._state(work) or {}).get('pid'))
try:
    tid, why = launch.agent_term_open('hub-agent', [sys.executable, '-c', 'import time; time.sleep(60)'], str(work), None,
                                      agent=True)
    tabs = at._call('/api/tabs', folder=work, port=port)
    check('agent: agent_term_open sends agent: true', any(t['id'] == tid and t.get('agent') for t in tabs), (tid, why, tabs))

    # ---- needs (#7, 4.2)
    dead, _ = launch.agent_term_open('top-agent-dies', [sys.executable, '-c', 'print("oops"); import sys; sys.exit(5)'],
                                     str(work), None, agent=True)
    got = wait(lambda: [n for n in server.agent_needs() if n.get('tab') == dead], 15)
    check('needs: a dead top-level agent is an agent item for the hub', bool(got) and got[0]['kind'] == 'agent'
          and 'DIED' in got[0]['text'] and got[0].get('need'), got)
    hs = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=hs.serve_forever, daemon=True).start()
    hp = hs.server_address[1]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def hub(method, path, body=None):
        req = urllib.request.Request(f'http://127.0.0.1:{hp}{path}', method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type': 'application/json'})
        try:
            with opener.open(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read() or b'{}')
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')

    code, s = hub('GET', '/api/state')
    check('needs: GET /api/state lists it in needs_you', code == 200 and
          any(n.get('kind') == 'agent' and n.get('tab') == dead for n in s.get('needs_you', [])), (code, str(s)[:300]))
    code, r = hub('POST', '/api/agent-needs-done', {'id': got[0]['need'] if got else ''})
    check('needs: POST /api/agent-needs-done takes it away', code == 200 and r.get('ok') and
          not [n for n in server.agent_needs() if n.get('tab') == dead], (code, r))
    code, r = hub('POST', '/api/agent-needs-done', {'id': 'a b'})
    check('needs: a malformed id is refused', code == 400, (code, r))
    hs.shutdown()

    # ---- limits (#10, 1.9)
    def opened(parent):
        return at._call('/api/open', {'name': 't', 'argv': [sys.executable, '-c', 'import time; time.sleep(120)'],
                                      'cwd': str(work), 'parent': parent, 'parent_server': sid if parent else ''},
                        folder=work, port=port)['id']

    sent = []
    start.urllib.request.build_opener = lambda *a: type('O', (), {'open': lambda self, r, timeout=0: sent.append(
        json.loads(r.data)) or type('R', (), {'read': lambda s: b'{"ok": true}', '__enter__': lambda s: s,
                                              '__exit__': lambda s, *e: None})()})()

    def run_start(me):
        os.environ.update(AGENT_TERM_TAB=me, AGENT_TERM_SERVER=sid)
        n = len(sent)
        try:
            from io import StringIO
            import contextlib
            err = StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(StringIO()):
                code = start.main(['-Message', 'x'])
            return code, err.getvalue(), len(sent) > n
        finally:
            os.environ.pop('AGENT_TERM_TAB'), os.environ.pop('AGENT_TERM_SERVER')

    top = opened('')
    c1 = opened(top)
    c2 = opened(c1)
    code, err, called = run_start(c1)
    check('limits: a child may start a grandchild (level 2)', code == 0 and called, (code, err))
    code, err, called = run_start(c2)
    check('limits: a grandchild may not start a level 3 agent; it says why; the hub is not called',
          code == 1 and not called and 'level' in err.lower(), (code, err))
    for _ in range(4):
        opened(top)
    code, err, called = run_start(top)
    check('limits: 5 running children: the 6th is refused, saying why', code == 1 and not called and '5' in err, (code, err))
    at._call('/api/close', {'id': c1}, folder=work, port=port)
    wait(lambda: not next((t for t in at._call('/api/tabs', folder=work, port=port) if t['id'] == c1), {}).get('alive', True), 10)
    code, err, called = run_start(top)
    check('limits: after one ended, a start is allowed again', code == 0 and called, (code, err))
finally:
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])

print(f'hub agent report tests: {fails} failed')
sys.exit(1 if fails else 0)
