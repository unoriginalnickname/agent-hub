"""The real terminal page (F:/development/tools/agent_term.py) as the hub's Agents workspace, end to end (owner 3 Dec 2026).
A PRIVATE terminal server (own folder, own port) runs one long tab on a fake .claude-account2 folder; the hub runs
in-process with one plug-in file pointing at that server ("place": "agents"). Headless Edge opens the hub. Checks:
the terminal page loads the hub's connector and gets the accounts (its tab shows the A2 tag and the planet picture),
it tells the hub its open tab (the terminal edge lit in Account 2's colour), and the hub's frame, not focused, never sizes
the console; with ?watch=1 it never does even when focused. The owner's own terminal server is never touched.
  py -3 F:/development/hub/tests/test_terminal_plugin.py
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
sys.path.append(os.environ.get('AGENT_TERM_TOOLS', 'F:/development/tools'))   # after the hub (own backlog.py)
import agent_term as at  # noqa: E402
import server  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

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


work, port = Path(tempfile.mkdtemp(prefix='hub-term-')), free_port()
cfg = Path(tempfile.mkdtemp(prefix='cfg-')) / '.claude-account2'
cfg.mkdir()
plugins = Path(tempfile.mkdtemp(prefix='hub-plugins-'))
(plugins / 'term.json').write_text(json.dumps({
    'name': 'Agent terminals', 'page': 'http://127.0.0.1:{port}/?t={token}', 'state': str(work / 'server.json'),
    'alive': 'http://127.0.0.1:{port}/api/ping', 'alive_match': {'app': 'agent_term'}, 'start': 'private test server',
    'place': 'agents', 'uses': ['accounts', 'shown'], 'gives': ['open', 'sheet']}), encoding='utf-8')
server.PLUGINS = plugins
try:
    ok, why = at.ensure_server(work, port)
    check('the private terminal server starts', ok, why)
    tid, why = at.open_tab('agent-on-a2', ['cmd', '/c', 'ping -n 600 127.0.0.1 >nul'], folder=work, port=port,
                           env=dict(os.environ, CLAUDE_CONFIG_DIR=str(cfg)))
    info = lambda: next(t for t in at._call('/api/tabs', folder=work, port=port) if t['id'] == tid)  # noqa: E731
    size0 = (info()['cols'], info()['rows'])
    srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{srv.server_address[1]}/'
    slot = next((s for s in server.status()['slots'] if s['id'] == 'account2'), None)
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel='msedge', args=['--use-angle=d3d11', '--ignore-gpu-blocklist'])
        posts = []
        page = b.new_page(viewport={'width': 1500, 'height': 950})
        page.on('request', lambda r: r.method == 'POST' and f':{port}/' in r.url and posts.append(r.url.split('/api/')[-1]))
        page.goto(url)
        page.wait_for_selector('.term iframe', timeout=20000)
        frame = None
        for _ in range(300):  # a cold first run once took over 10 s to load the frame
            frame = next((f for f in page.frames if f.url.startswith(f'http://127.0.0.1:{port}/')), None)
            if frame and frame.evaluate('!!window.hub && !!document.querySelector(".tab .acc")'):
                break
            time.sleep(0.1)
        if frame is None:
            check('the terminal page loads inside the hub within 30 s', False, [f.url for f in page.frames])
            raise SystemExit(1)
        tag = None
        for _ in range(50):
            tag = frame.evaluate('(document.querySelector(".tab .acc") || {}).textContent')
            if tag == (slot or {}).get('tag', 'A2'):
                break
            time.sleep(0.1)
        check('the terminal page loads the hub connector', frame.evaluate('!!window.hub && window.hub.origin') == url.rstrip('/'))
        check("its tab shows the account's tag from the hub", tag == (slot or {}).get('tag', 'A2'), tag)
        pic = ''
        for _ in range(50):
            pic = frame.evaluate('(document.querySelector(".tab img.planet") || {}).src || ""')
            if pic:
                break
            time.sleep(0.1)
        check("and the account's planet picture (the hub's accounts arrived, not the page's defaults)", pic.startswith('data:image/png'), pic[:40])
        check('in the hub the terminal shows no driver progress lines (the Drivers panel has them)',
              frame.evaluate('getComputedStyle(document.getElementById("progress")).display') == 'none')
        # owner 4 Dec 2026 (session 14): no corner planet any more; the open tab's account lights the terminal's edge in
        # its colour, and the hub list's open row carries that account's planet and tag
        page.wait_for_selector('.term.lit', timeout=10000)
        edge = page.evaluate("getComputedStyle(document.querySelector('.term.lit')).getPropertyValue('--acc').trim()")
        check("the open tab's account lights the terminal edge in Account 2's colour", edge.lower() == '#2ad6b9', edge)
        time.sleep(1.5)
        # only meaningful when the headless frame reports no focus (fallout/tools/tests/test_agent_term_page.py
        # covers focus properly with a stub)
        if not frame.evaluate('document.hasFocus()'):
            check('the hub frame, not focused, sized nothing', not [p for p in posts if p in ('resize', 'size')], posts)
        page.close()

        posts.clear()
        page = b.new_page(viewport={'width': 900, 'height': 600})
        page.on('request', lambda r: r.method == 'POST' and f':{port}/' in r.url and posts.append(r.url.split('/api/')[-1]))
        page.goto(url + '?watch=1')
        page.wait_for_selector('.term iframe', timeout=20000)
        time.sleep(2)
        fr = next(f for f in page.frames if f.url.startswith(f'http://127.0.0.1:{port}/'))
        fr.evaluate('window.dispatchEvent(new Event("focus"))')
        fr.click('.tab')
        time.sleep(1)
        check('?watch=1: the framed terminal posts nothing, even focused and clicked', not posts, posts)
        check('?watch=1: the console keeps its size', (info()['cols'], info()['rows']) != (0, 0) and
              ((info()['cols'], info()['rows']) == size0 or 'resize' not in posts), (size0, info()))
        b.close()
    srv.shutdown()
finally:
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])
    check('the private terminal server is stopped', not at.running(work, port))

print(f'hub terminal plug-in tests: {fails} failed')
sys.exit(1 if fails else 0)
