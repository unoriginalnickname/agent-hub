"""The terminal server's tree is the one truth about parents (owner 5 Dec 2026), from the hub's side. A PRIVATE terminal
server and an in-process hub; launch.launch is replaced by a recorder, so no agent is ever started.
  caller    a bare POST /api/launch from a process inside a tab, naming no parent (or another tab), reaches the launch
            with that tab as the parent; from outside any tab the request is passed on as it came; a browser's request
            (it sends Origin) is never given a parent
  move      in the hub's agent list a row dropped on the middle of another becomes its child (the terminal server's tree
            says so); on the top-level strip it leaves its parent; a row is not offered its own child
The agent_term used is AGENT_TERM_TOOLS (default F:/development/tools).
  py -3 tests/test_agent_parent.py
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
TOOLS = os.environ.get('AGENT_TERM_TOOLS', 'F:/development/tools')
sys.path.append(TOOLS)   # after the hub (own backlog.py)
import agent_term as at  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'), flush=True)
    fails += 0 if ok else 1


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait(fn, s=10):
    end = time.time() + s
    while True:
        v = fn()
        if v or time.time() > end:
            return v
        time.sleep(0.1)


work, port = Path(tempfile.mkdtemp(prefix='hub-parent-')), free_port()
os.environ.update(AGENT_TERM_DIR=str(work), AGENT_TERM_PORT=str(port))
for k in ('AGENT_TERM_TAB', 'AGENT_TERM_SERVER'):
    os.environ.pop(k, None)
launch.AGENT_TERM = Path(TOOLS) / 'agent_term.py'
asked = []
launch.launch = lambda req, status: asked.append(dict(req)) or {'ok': True, 'tab': '99'}
plugins = Path(tempfile.mkdtemp(prefix='hub-plugins-'))
real = json.loads((HUB / 'plugins' / 'agent-terminals.json').read_text(encoding='utf-8'))
(plugins / 'term.json').write_text(json.dumps(dict(
    real, page='http://127.0.0.1:{port}/?t={token}', state=str(work / 'server.json'),
    alive='http://127.0.0.1:{port}/api/ping', start='private test server')), encoding='utf-8')
server.PLUGINS = plugins
LONG = ['cmd', '/c', 'ping -n 600 127.0.0.1 >nul']
# posts to the hub from inside a tab, as an agent that names no parent (or a wrong one) would
(work / 'caller.py').write_text(r'''import json, sys, time, urllib.request
url, other = sys.argv[1:3]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def post(body):
    r = urllib.request.Request(url + "api/launch", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    print(opener.open(r, timeout=30).read().decode(), flush=True)
post({"message": "bare"})
post({"message": "wrong", "parent": other, "parent_server": "1:1"})
print("posted both", flush=True)
time.sleep(600)
''', encoding='utf-8')

try:
    ok, why = at.ensure_server(work, port)
    check('the private terminal server starts', ok, why)
    srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{srv.server_address[1]}/'
    opn = lambda name, argv=LONG, parent='': at._call('/api/open', {'name': name, 'argv': argv, 'cwd': str(work),  # noqa: E731
                                            'parent': parent, 'parent_server': f"{port}:{at._state(work)['pid']}"},
                                            folder=work, port=port)['id']
    parent_of = lambda i: next((t['parent'] for t in at._call('/api/tabs', folder=work, port=port) if t['id'] == i), None)  # noqa: E731
    A = opn('tab a')
    F = opn('caller tab', [sys.executable, str(work / 'caller.py'), url, A])
    wait(lambda: len(asked) >= 2, 30)
    got = {r['message']: (r.get('parent'), r.get('parent_server')) for r in asked}
    sid = f"{port}:{at._state(work)['pid']}"
    check('caller: a bare POST /api/launch from inside a tab gets that tab as parent', got.get('bare') == (F, sid), got)
    check('caller: also when it names another tab or server', got.get('wrong') == (F, sid), got)
    import urllib.request
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(body, headers=()):
        n = len(asked)
        r = urllib.request.Request(url + 'api/launch', data=json.dumps(body).encode(),
                                   headers=dict({'Content-Type': 'application/json'}, **dict(headers)))
        direct.open(r, timeout=30).read()
        return asked[n] if len(asked) > n else {}
    r = post({'message': 'outside'})
    check('caller: from outside any tab the request stays as it came', 'parent' not in r and 'parent_server' not in r, r)

    P, C = opn('row p'), None
    C = opn('row c')
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel='msedge')
        page = b.new_page(viewport={'width': 1600, 'height': 1000})
        page.on('pageerror', lambda e: print('PAGEERROR', e))
        page.on('console', lambda m: m.type == 'error' and print('CONSOLE', m.text))
        page.goto(url + '#agents')
        row = lambda i: page.locator(f'.atree .at-row[data-id="{i}"]')   # noqa: E731
        if not wait(lambda: row(C).count() == 1, 40):
            page.screenshot(path=str(work / 'x.png'))
            print('NOROW', work / 'x.png', page.locator('.atree .at-row').count(), [f.url[:60] for f in page.frames], at._call('/api/tabs', folder=work, port=port)[:1])

        def drag(i, to, where=0.5):
            box = to.bounding_box()
            row(i).drag_to(to, target_position={'x': 60, 'y': box['height'] * where})
        time.sleep(1)
        drag(C, row(P))
        check('move: a row dropped on the middle of another becomes its child', wait(lambda: parent_of(C) == P, 6), parent_of(C))
        check('move: and the hub draws it one step in', wait(lambda: row(C).get_attribute('data-depth') == '1', 6),
              row(C).get_attribute('data-depth'))
        drag(P, row(C))
        time.sleep(1)
        check('move: a tab dropped on its own child changes nothing', parent_of(P) == '' and parent_of(C) == P,
              (parent_of(P), parent_of(C)))
        s = row(C).bounding_box()
        page.mouse.move(s['x'] + 60, s['y'] + s['height'] / 2)
        page.mouse.down()
        page.mouse.move(s['x'] + 70, s['y'] + s['height'] / 2 + 20, steps=4)
        strip = page.locator('.atree .at-top')
        seen = wait(lambda: strip.count() == 1, 3)
        check('move: while a child row is dragged a top-level strip shows', seen)
        if seen:
            t = strip.bounding_box()
            page.mouse.move(t['x'] + 40, t['y'] + t['height'] / 2, steps=6)
            page.mouse.move(t['x'] + 44, t['y'] + t['height'] / 2, steps=2)
        page.mouse.up()
        check('move: dropped on it the tab goes to the top level', wait(lambda: parent_of(C) == '', 6), parent_of(C))
        wait(lambda: row(C).get_attribute('data-depth') == '0', 6)
        r = page.evaluate('''() => fetch('/api/launch', {method: 'POST', headers: {'Content-Type': 'application/json'},
                             body: JSON.stringify({message: 'browser'})}).then(r => r.status)''')
        last = asked[-1]
        check("caller: a browser's request is never given a parent", r == 200 and last.get('message') == 'browser' and
              'parent' not in last, (r, last))
        b.close()
    srv.shutdown()
finally:
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])
    check('the private terminal server is stopped', not at.running(work, port))

print(f'hub agent parent tests: {fails} failed')
sys.exit(1 if fails else 0)
