"""TASK-679 in the hub (owner 4 Dec 2026: many terminals in view at once, drag and drop, x takes one out, own names).
A PRIVATE terminal server (own folder, own port; AGENT_TERM_TOOLS picks the agent_term, default the fallout main
checkout) runs three stand-in agents; the hub runs in-process with a plug-in file that uses view/add/rename. Checks:
  - the hub's list head has All / Single; All puts every running agent in the terminal grid, the rows get the in-view mark
  - Single goes back to one terminal
  - a row's + puts that agent beside the open one
  - dragging a hub row onto the terminal frame adds it
  - double click a name in the hub list, type, Enter: the terminal server keeps the name and the row shows it
The owner's own servers are never touched.
  py -3 tests/test_grid_hub.py      (AGENT_TERM_TOOLS=F:/development/worktrees/fallout/task-679/tools before merge)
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
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'), flush=True)
    fails += 0 if ok else 1


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait(fn, s=10):
    t0 = time.time()
    while time.time() - t0 < s:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return fn()


work, port = Path(tempfile.mkdtemp(prefix='hub-grid-')), free_port()
plugins = Path(tempfile.mkdtemp(prefix='hub-plugins-'))
manifest = json.loads((HUB / 'plugins' / 'agent-terminals.json').read_text(encoding='utf-8'))
check('the agent-terminals manifest uses view, add and rename', {'view', 'add', 'rename'} <= set(manifest['uses']), manifest['uses'])
(plugins / 'term.json').write_text(json.dumps({
    'name': 'Agent terminals', 'page': 'http://127.0.0.1:{port}/?t={token}', 'state': str(work / 'server.json'),
    'alive': 'http://127.0.0.1:{port}/api/ping', 'alive_match': {'app': 'agent_term'}, 'start': 'private test server',
    'place': 'agents', 'uses': manifest['uses'], 'gives': manifest['gives']}), encoding='utf-8')
server.PLUGINS = plugins
LONG = ['cmd', '/c', 'ping -n 600 127.0.0.1 >nul']
try:
    ok, why = at.ensure_server(work, port)
    check('the private terminal server starts', ok, why)
    env = dict(os.environ, CLAUDE_CONFIG_DIR='')
    ids = [at.open_tab(f'agent {i}', LONG, folder=work, port=port, env=env)[0] for i in (1, 2, 3)]
    tab = lambda tid: next(t for t in at._call('/api/tabs', folder=work, port=port) if t['id'] == tid)  # noqa: E731

    srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{srv.server_address[1]}/'
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel='msedge')
        ctx = b.new_context(viewport={'width': 1600, 'height': 950})
        page = ctx.new_page()
        page.set_default_timeout(20000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('dialog', lambda d: d.accept())
        page.goto(url + '#agents')
        page.wait_for_selector('.term iframe')
        frame = wait(lambda: next((f for f in page.frames if f.url.startswith(f'http://127.0.0.1:{port}/') and
                                   f.evaluate('!!window.hub')), None), 30)
        if frame is None:
            check('the terminal page loads inside the hub', False, [f.url for f in page.frames])
            raise SystemExit(1)
        frame.evaluate("localStorage.removeItem('agentTermView')")
        wait(lambda: len(page.query_selector_all('.atree .at-row.tab')) == 3, 15)
        cells = lambda: frame.evaluate("[...document.querySelectorAll('#term .pane.cell')].map(e => e.dataset.id).sort()")  # noqa: E731
        view = page.locator('.atree .at-views')
        check('the list head has All and Single', wait(lambda: view.count() == 1) and view.locator('button').count() == 2)

        view.locator('button', has_text='All').click()
        check('All: every running agent in the terminal grid', wait(lambda: cells() == sorted(ids)), cells())
        check('the rows of agents in view carry the mark', wait(lambda: len(page.query_selector_all('.atree .at-row.inview')) == 3),
              len(page.query_selector_all('.atree .at-row.inview')))
        if os.environ.get('HUB_GRID_SHOT'):
            time.sleep(1)
            page.screenshot(path=os.environ['HUB_GRID_SHOT'])

        view.locator('button', has_text='Single').click()
        check('Single: one terminal again', wait(lambda: cells() == [] and frame.evaluate("document.querySelectorAll('#term .pane.on').length") == 1),
              cells())

        act = frame.evaluate('active')
        other = next(i for i in ids if i != act)
        page.hover(f'.at-row[data-id="{other}"]')
        page.click(f'.at-row[data-id="{other}"] .at-add')
        check("a row's + puts it beside the open one", wait(lambda: cells() == sorted([act, other])), cells())

        third = next(i for i in ids if i not in (act, other))
        # drag the row: the hub lays a drop zone over the frame; drop it on the LEFT half of the first cell
        src = page.locator(f'.at-row[data-id="{third}"] .at-body').bounding_box()
        page.mouse.move(src['x'] + 40, src['y'] + src['height'] / 2)
        page.mouse.down()
        page.mouse.move(src['x'] + 60, src['y'] + src['height'] / 2, steps=4)
        zone = wait(lambda: page.query_selector('.term-drop'), 5)
        check('while a row is dragged a drop zone covers the terminal', bool(zone))
        ifr = page.locator('.term iframe').bounding_box()
        first_cell = frame.evaluate("(() => { const e = [...document.querySelectorAll('#term .pane.cell')].sort((x, y) => (+x.style.order) - (+y.style.order))[0]; const r = e.getBoundingClientRect(); return {id: e.dataset.id, x: r.left, y: r.top, w: r.width, h: r.height} })()")
        page.mouse.move(ifr['x'] + first_cell['x'] + 30, ifr['y'] + first_cell['y'] + first_cell['h'] / 2, steps=8)
        page.mouse.up()
        order = lambda: frame.evaluate("viewIds()")  # noqa: E731
        check('dragging a hub row onto the terminal adds it, before the cell it was dropped on (left half)',
              wait(lambda: order()[:1] == [third] and len(order()) == 3, 5), order())
        check('and the drop zone goes away', wait(lambda: page.query_selector('.term-drop') is None, 3))

        page.dblclick(f'.at-row[data-id="{third}"] .at-name')
        page.fill('.atree input.at-rename', 'Docs review')
        page.press('.atree input.at-rename', 'Enter')
        check('a name typed in the hub list is kept by the terminal server', wait(lambda: tab(third)['label'] == 'Docs review'), tab(third))
        check('and the hub row shows it', wait(lambda: (page.text_content(f'.at-row[data-id="{third}"] .at-name') or '') == 'Docs review'))

        # owner 4 Dec 2026 "no way to move tabs around": drag a hub row up or down the list among its siblings
        page.evaluate("localStorage.removeItem('hub-agent-order')")
        rows = lambda: page.evaluate("[...document.querySelectorAll('.atree .at-row.tab')].map(e => e.dataset.id)")  # noqa: E731
        start = rows()
        top = page.locator(f'.at-row[data-id="{start[0]}"]')
        page.locator(f'.at-row[data-id="{start[2]}"] .at-body').drag_to(top, target_position={'x': 80, 'y': 4})
        want = [start[2], start[0], start[1]]
        check('dragging a hub row onto the upper half of another puts it before', wait(lambda: rows() == want, 5), f'{rows()} want {want}')
        bh = top.bounding_box()['height']
        page.locator(f'.at-row[data-id="{want[0]}"] .at-body').drag_to(page.locator(f'.at-row[data-id="{want[2]}"]'), target_position={'x': 80, 'y': bh - 4})
        want = [want[1], want[2], want[0]]
        check('onto the lower half: after', wait(lambda: rows() == want, 5), f'{rows()} want {want}')
        check('the drop zone over the terminal is gone after a list drag', wait(lambda: page.query_selector('.term-drop') is None, 3))
        page.reload()
        page.wait_for_selector('.term iframe')
        frame = wait(lambda: next((f for f in page.frames if f.url.startswith(f'http://127.0.0.1:{port}/') and
                                   f.evaluate('!!window.hub')), None), 30)
        check('the hub list order is kept across a reload', wait(lambda: rows() == want, 15), f'{rows()} want {want}')

        # minimize a cell to its title bar in the terminal: the hub row says so; a click on the row opens it again
        wait(lambda: len(frame.evaluate('viewIds()')) == 3, 10)
        mini_id = frame.evaluate('viewIds()')[1]
        frame.click(f'#term .pane[data-id="{mini_id}"] .cap .min')
        check('a minimized cell is marked in the hub list', wait(lambda: 'minimized' in (page.get_attribute(f'.at-row[data-id="{mini_id}"]', 'class') or ''), 5))
        page.click(f'.at-row[data-id="{mini_id}"] .at-body')
        check('a click on its hub row opens it again', wait(lambda: frame.evaluate('minIds()') == [] and frame.evaluate('active') == mini_id, 5),
              frame.evaluate('[minIds(), active]'))
        check('no page errors', not errors, errors)
        b.close()
    srv.shutdown()
finally:
    at.main(['stop', '-Port', str(port), '-Dir', str(work)])
    check('the private terminal server is stopped', not at.running(work, port))

print(f'hub grid tests: {fails} failed')
sys.exit(1 if fails else 0)
