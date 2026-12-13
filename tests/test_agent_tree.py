"""TASK-676 (owner 4 Dec 2026): in the hub, the HUB draws the agent list beside the terminal with its own live planets
("the way we have galaxies, the account logo symbol, the animated stuff"). A PRIVATE terminal server (own folder, own
port) runs a parent tab on a fake .claude-account2, a child tab started from it, a grandchild, and one built-in
sub-agent row (the hook's POST /api/subagent); the hub runs in-process with a plug-in file that uses "tablist",
"select", "close" and gives "tabs". Headless Edge opens the hub. Checks:
  - the terminal page hides its own list (the hub said tablist = hub) and the console takes the frame's full width
  - the hub lists parent > child > grandchild with one step more indent each, the sub-agent as a moon under its tab
  - every agent row has a live planet canvas from the shared renderer (no WebGL context of its own), smaller for a child
  - each child has an orbit line to its parent; the running sub-agent pulses, a done one is dim
  - clicking a hub row opens that tab in the terminal (the page's open tab changes, and the hub row is lit)
  - a tab on the everyday login (started outside the hub, CLAUDE_CONFIG_DIR empty) has the planet and tag of the slot
    with the same login, in the hub list and in the terminal's own tab (owner 5 Dec 2026 "they don't have their icon")
  - clicking the sub-agent shows its transcript in the terminal; closing an ended tab from the hub removes it
The agent_term used is AGENT_TERM_TOOLS (default F:/development/tools). The owner's own servers are never touched.
  py -3 tests/test_agent_tree.py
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


def wait(fn, s=10):
    end = time.time() + s
    while True:
        v = fn()
        if v or time.time() > end:
            return v
        time.sleep(0.1)


work, port = Path(tempfile.mkdtemp(prefix='hub-tree-')), free_port()
cfg = Path(tempfile.mkdtemp(prefix='cfg-')) / '.claude-account2'
cfg.mkdir()
sub_dir = Path(tempfile.mkdtemp(prefix='proj-')) / 'sess1' / 'subagents'
sub_dir.mkdir(parents=True)
(sub_dir / 'agent-moon1.jsonl').write_text(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': 'Find the orbit code'}}) + '\n', encoding='utf-8')
plugins = Path(tempfile.mkdtemp(prefix='hub-plugins-'))
(plugins / 'term.json').write_text(json.dumps({
    'name': 'Agent terminals', 'page': 'http://127.0.0.1:{port}/?t={token}', 'state': str(work / 'server.json'),
    'alive': 'http://127.0.0.1:{port}/api/ping', 'alive_match': {'app': 'agent_term'}, 'start': 'private test server',
    'place': 'agents', 'uses': ['accounts', 'shown', 'tablist', 'select', 'close'], 'gives': ['open', 'sheet', 'tabs']}),
    encoding='utf-8')
server.PLUGINS = plugins
# a fake everyday folder, logged in as the registry's account2: the owner's own ~/.claude login is not relied on
slot2 = next(s for s in json.loads(server.REGISTRY.read_text(encoding='utf-8'))['slots'] if s['id'] == 'account2')
server.EVERYDAY = Path(tempfile.mkdtemp(prefix='everyday-')) / '.claude'
server.EVERYDAY.mkdir()
(server.EVERYDAY / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': slot2['email']}}), encoding='utf-8')
SHOTS = os.environ.get('HUB_TREE_SHOTS')   # a folder: dark/light shots and 3 in a row of the motion
LONG = ['cmd', '/c', 'ping -n 600 127.0.0.1 >nul']
try:
    ok, why = at.ensure_server(work, port)
    check('the private terminal server starts', ok, why)
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(cfg))
    srv_id = f"{port}:{at._state(work)['pid']}"
    P, _ = at.open_tab('parent agent', LONG, folder=work, port=port, env=env)
    opn = lambda name, parent, argv=LONG: at._call('/api/open', {'name': name, 'argv': argv, 'cwd': str(work), 'env': env,  # noqa: E731
                                                              'parent': parent, 'parent_server': srv_id}, folder=work, port=port)['id']
    C = opn('child agent', P)
    G = opn('grandchild run', C)
    D = opn('ended child', P, ['cmd', '/c', 'exit 3'])   # failed: kept 600 s (one that ended well goes after 5 s)
    r = at._call('/api/subagent', {'event': 'start', 'agent_id': 'moon1', 'agent_type': 'Explore', 'description': 'Find the orbit code',
                                   'parent': C, 'parent_server': srv_id, 'transcript': str(sub_dir / 'agent-moon1.jsonl')}, folder=work, port=port)
    check('a sub-agent row is made under the child', r.get('parent') == C, r)
    at._call('/api/subagent', {'event': 'start', 'agent_id': 'moon2', 'agent_type': 'general', 'description': 'Old search',
                               'parent': P, 'parent_server': srv_id}, folder=work, port=port)
    at._call('/api/subagent', {'event': 'stop', 'agent_id': 'moon2', 'parent': P, 'parent_server': srv_id}, folder=work, port=port)
    wait(lambda: any(t['id'] == D and not t['alive'] for t in at._call('/api/tabs', folder=work, port=port)))

    srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{srv.server_address[1]}/'
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel='msedge', args=['--use-angle=d3d11', '--ignore-gpu-blocklist'])
        page = b.new_page(viewport={'width': 1600, 'height': 950})
        page.on('dialog', lambda d: d.accept())

        def cls(sel):   # '' when the element is missing (a FAIL line, not a 30 s timeout)
            e = page.query_selector(sel)
            return (e.get_attribute('class') or '') if e else ''

        def click(sel):
            e = page.query_selector(sel)
            if e:
                e.click()
            return bool(e)
        page.goto(url + '#agents')
        page.wait_for_selector('.term iframe', timeout=20000)
        frame = wait(lambda: next((f for f in page.frames if f.url.startswith(f'http://127.0.0.1:{port}/') and
                                   f.evaluate('!!window.hub')), None), 30)
        if frame is None:
            check('the terminal page loads inside the hub within 30 s', False, [f.url for f in page.frames])
            raise SystemExit(1)
        hidden = wait(lambda: frame.evaluate('getComputedStyle(document.getElementById("side")).display') == 'none', 10)
        check("in the hub the terminal page hides its own list (the hub draws it)", hidden)
        check('and the console takes the full width of its frame', frame.evaluate('document.getElementById("term").offsetLeft') == 0,
              frame.evaluate('document.getElementById("term").offsetLeft'))
        rows = wait(lambda: page.query_selector_all('.atree .at-row') if len(page.query_selector_all('.atree .at-row')) >= 6 else None, 15) or []
        got = [(x.get_attribute('data-id'), x.get_attribute('data-depth'), x.get_attribute('data-kind')) for x in rows]
        want = [(P, '0', 'tab'), ('sub-moon2', '1', 'sub'), (C, '1', 'tab'), ('sub-moon1', '2', 'sub'), (G, '2', 'tab'), (D, '1', 'tab')]
        check('the hub lists parent > child > grandchild, sub-agents as moons under their tab', got == want, got)
        x0 = {x.get_attribute('data-id'): x.query_selector('.at-body').bounding_box()['x'] for x in rows}
        check('each step deeper starts further right', x0.get(P, 0) < x0.get(C, 0) < x0.get(G, 0), x0)
        pl = {x.get_attribute('data-id'): x.query_selector('canvas.pl') for x in rows}
        check('a top agent row has a live planet canvas', bool(pl.get(P)), {k: bool(v) for k, v in pl.items()})
        # owner 4 Dec 2026 "subagents arent spawning with [the moon type]": an agent started by another agent is a moon
        # (account colour, a little bigger than a built-in sub-agent's moon), not a planet; it pulses while it runs
        tm = {k: page.query_selector(f'.at-row[data-id="{k}"] .at-sys > .moon.tabmoon') for k in (C, G, D)}
        check('an agent started by another agent is a moon, not a planet', all(tm.values()) and not any(pl.get(k) for k in (C, G, D)),
              {k: (bool(v), bool(pl.get(k))) for k, v in tm.items()})
        size = lambda e: e.bounding_box()['width'] if e else 0  # noqa: E731
        sub_moon = page.query_selector('.at-row[data-id="sub-moon1"] .moon')
        check('its moon is smaller than the parent planet and bigger than a sub-agent moon',
              size(sub_moon) < size(tm[C]) < size(pl.get(P)), (size(pl.get(P)), size(tm[C]), size(sub_moon)))
        check('a running child agent moon pulses, an ended one is still', 'run' in (tm[C].get_attribute('class') or '') and
              'run' not in (tm[D].get_attribute('class') or ''), (tm[C].get_attribute('class'), tm[D].get_attribute('class')))
        time.sleep(1)   # a few frames of the shared renderer
        # a canvas holding a WebGL context answers null to getContext('2d'); asking for 'webgl' here would make one
        check('the planets come from the shared renderer: every list canvas is a plain 2D picture (no WebGL context per row)',
              page.evaluate('(() => { const cs = [...document.querySelectorAll(".atree canvas")]; return cs.length > 0 && cs.every(c => c.getContext("2d") !== null) })()'))
        n_orbits = page.evaluate('document.querySelectorAll(".atree svg .orbit").length')
        check('each child (tab or sub-agent) has an orbit line to its parent', n_orbits == 5, n_orbits)
        moon1 = page.query_selector(f'.at-row[data-id="sub-moon1"] .moon')
        moon2 = page.query_selector(f'.at-row[data-id="sub-moon2"] .moon')
        check('a running sub-agent pulses (animated), a done one is dim and still',
              moon1 and 'run' in moon1.get_attribute('class') and page.evaluate('e => getComputedStyle(e).animationName', moon1) != 'none' and
              moon2 and 'run' not in moon2.get_attribute('class') and page.evaluate('e => getComputedStyle(e).animationName', moon2) == 'none')
        check('the ended tab shows as ended', 'ended' in cls(f'.at-row[data-id="{D}"]'))
        planet_px = page.evaluate('''() => { const c = document.querySelector('.atree .at-row canvas.pl'); if (!c) return 0; const g = c.getContext('2d');
              const d = g.getImageData(0, 0, c.width, c.height).data; let lit = 0; for (let i = 0; i < d.length; i += 4) if (d[i] + d[i+1] + d[i+2] > 120) lit++; return lit }''')
        check('a planet is drawn (lit pixels in its canvas)', planet_px > 20, planet_px)

        click(f'.at-row[data-id="{P}"] .at-body')
        act = wait(lambda: frame.evaluate('(document.querySelector(".tab.on") || {}).textContent || ""').find('parent agent') >= 0, 5)
        check('clicking a hub row opens that tab in the terminal', act)
        lit = wait(lambda: 'on' in cls(f'.at-row[data-id="{P}"]').split(), 5)
        check('and the hub row of the open tab is lit', lit, cls(f'.at-row[data-id="{P}"]'))
        click('.at-row[data-id="sub-moon1"] .at-body')
        sub_js = 'document.getElementById("subview").classList.contains("on") && document.querySelector("#subview pre").textContent'
        # wait for the transcript itself: "loading..." shows first and is truthy, so a plain wait could stop on it
        wait(lambda: 'Find the orbit code' in (frame.evaluate(sub_js) or ''), 6)
        sv = frame.evaluate(sub_js)
        check("clicking the sub-agent shows its transcript in the terminal", sv and 'Find the orbit code' in sv, sv)
        if SHOTS:
            out = Path(SHOTS)
            out.mkdir(parents=True, exist_ok=True)
            click(f'.at-row[data-id="{C}"] .at-body')
            time.sleep(1.5)
            box = page.query_selector('.term').bounding_box()
            clip = {'x': box['x'], 'y': box['y'], 'width': min(box['width'], 720), 'height': min(box['height'], 520)}
            page.screenshot(path=str(out / 'hub-tree-dark.png'))
            for i in range(3):
                page.screenshot(path=str(out / f'motion-{i + 1}.png'), clip=clip)
                time.sleep(0.45)
            page.evaluate("[...document.querySelectorAll('button')].find(x => /Light theme/.test(x.textContent))?.click()")
            time.sleep(1.2)
            page.screenshot(path=str(out / 'hub-tree-light.png'))
            click('.atree .at-fold')
            time.sleep(0.8)
            page.screenshot(path=str(out / 'hub-tree-folded.png'), clip=clip)
            click('.atree .at-fold')
            time.sleep(0.5)
        click(f'.at-row[data-id="{D}"] .at-x')
        gone = wait(lambda: not any(t['id'] == D for t in at._call('/api/tabs', folder=work, port=port)), 6)
        check('closing an ended tab from the hub list removes it', gone)
        gone_row = wait(lambda: page.query_selector(f'.at-row[data-id="{D}"]') is None, 6)
        check('and its row leaves the hub list', gone_row)
        # opened as F:/development/fallout/tools/start-agent.py does from a chat outside the hub: no parent, not marked
        # as an agent, on the everyday login
        E, _ = at.open_tab('outside agent', LONG, folder=work, port=port, env=dict(os.environ, CLAUDE_CONFIG_DIR=''))
        row = f'.atree .at-row[data-id="{E}"]'
        lit_js = """s => { const c = document.querySelector(s + ' canvas.pl'); if (!c) return 0; const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
              let lit = 0; for (let i = 0; i < d.length; i += 4) if (d[i] + d[i+1] + d[i+2] > 120) lit++; return lit }"""
        check('a tab on the everyday login has a row', wait(lambda: page.query_selector(row), 10))
        lit = wait(lambda: page.evaluate(lit_js, row) > 20, 5)
        check('and a drawn planet', lit, page.evaluate('s => (document.querySelector(s + " .at-sys") || {}).innerHTML', row))
        meta = page.evaluate('s => (document.querySelector(s + " .at-meta b") || {}).textContent', row)
        check("and the tag of the slot with the same login", meta == slot2['tag'], meta)
        tab_js = 'id => (document.querySelector(`.tab[data-id="${id}"] img.planet`) || {}).src || ""'
        pic = wait(lambda: frame.evaluate(tab_js, E), 5)
        check("the terminal's own tab (and grid title) gets that planet picture", str(pic).startswith('data:image/png'), str(pic)[:40])
        b.close()
    srv.shutdown()
finally:
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])
    check('the private terminal server is stopped', not at.running(work, port))

print(f'hub agent tree tests: {fails} failed')
sys.exit(1 if fails else 0)
