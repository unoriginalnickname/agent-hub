"""Browser test of the hub page (redesign): every tab renders from the real data, the Agents tab has the workspace first
(nothing above it but the header), there is no Needs you section anywhere (owner 10 Dec 2026), the Start sheet drafts its message from a
card and closes, a to-do tick writes the file and comes back, the theme switches, and the console stays clean.
The accounts are the test's own (TASK-721): two made-up logged-in folders, so the live accounts' usage decides nothing.
New agent and the Start sheet are checked with one account recommended and with none (then no account is preselected).
Plug-in contract: a fake plug-in page on another port ("place": "agents") loads the hub's connector, gets the accounts,
and its "open" message puts that account's planet in the terminal's corner; a message from any other window is ignored.
The hub runs in-process against a COPY of TODO.md, with only the fake plug-in (no live terminal frame); no Start
button that would open a real tab is ever pressed. Needs Python Playwright and Edge or Chrome, and app/dist built.
  py -3 F:/development/hub/tests/test_page.py [-Shots <folder>]
"""
import json
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import board  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402
import usage  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


shots = Path(sys.argv[sys.argv.index('-Shots') + 1]) if '-Shots' in sys.argv else None
tmp = Path(tempfile.mkdtemp(prefix='hub-page-'))
shutil.copy(server.TODO, tmp / 'TODO.md')
server.TODO = tmp / 'TODO.md'
# TASK-785: a press of Refresh never runs claude here, and never writes the hub's own cache
usage.FETCHED = tmp / 'usage-fetched.json'
answer = threading.Event()


def fake_ask(folder):
    answer.wait(15)
    return 'Current session: 11% used\nCurrent week (all models): 22% used'


usage.ask = fake_ask


# TASK-721: the accounts are made up here, never the live ones
def account(name, email):
    f = tmp / name
    f.mkdir()
    (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': email}}), encoding='utf-8')
    return f


def used(f, percent):
    """That % used in both windows of the account in folder f."""
    now = datetime.now(timezone.utc)
    rl = {k: {'used_percentage': percent, 'resets_at': (now + d).timestamp()}
          for k, d in (('five_hour', timedelta(hours=2)), ('seven_day', timedelta(days=4)))}
    (f / 'usage-latest.json').write_text(json.dumps({'at': now.isoformat(), 'rate_limits': rl}), encoding='utf-8')


one, two, everyday = account('a1', 'a@x'), account('a2', 'b@x'), account('everyday', 'a@x')
used(one, 40)
used(two, 10)
server.REGISTRY = tmp / 'accounts.json'
server.REGISTRY.write_text(json.dumps({'slots': [
    {'id': f'account{i}', 'label': f'Account {i}', 'tag': f'A{i}', 'colour': c, 'folder': str(f), 'email': e}
    for i, f, e, c in ((1, one, 'a@x', '#a885f5'), (2, two, 'b@x', '#2ad6b9'))]}), encoding='utf-8')
real_status = server.status
server.status = lambda now=None: real_status(now, server.REGISTRY, everyday)
# the Start sheet's draft is made up too: the test reads no card
launch.sheet = lambda query: {'title': 'A card', 'folder': str(tmp), 'card': None, 'kind': None, 'handoff': None,
                              'message': 'hello', 'on_card': []} if query.get('card') else {}
(tmp / 'plugins').mkdir()
server.PLUGINS = tmp / 'plugins'
# the fake plug-in: a page on its own port that loads the hub's connector like the terminal page does
fake = tmp / 'fake'
fake.mkdir()
(fake / 'index.html').write_text("""<!doctype html><title>fake</title><body>fake plug-in<script>
window.got = {};
const s = document.createElement('script');
s.src = new URL(document.referrer).origin + '/connector.js';
s.onload = () => {
  hub.on('accounts', a => { window.got.accounts = a; });
  hub.on('shown', v => { window.got.shown = v; });
  hub.ready();
};
document.head.appendChild(s);
</script></body>""", encoding='utf-8')
from functools import partial  # noqa: E402
from http.server import SimpleHTTPRequestHandler  # noqa: E402


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


fsrv = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=str(fake)))
threading.Thread(target=fsrv.serve_forever, daemon=True).start()
fake_url = f'http://127.0.0.1:{fsrv.server_address[1]}/index.html'
(tmp / 'plugins' / 'fake-term.json').write_text(json.dumps({
    'name': 'Fake terminal', 'page': fake_url, 'start': 'nothing', 'place': 'agents',
    'uses': ['accounts', 'shown', 'bogus'], 'gives': ['open', 'sheet']}), encoding='utf-8')
# the board's frame shows a stand-in page: the test never starts or touches the owner's real board
(fake / 'board.html').write_text('<!doctype html><title>board</title><body>stand-in board</body>', encoding='utf-8')
board.BOARD.url = fake_url.replace('index.html', 'board.html')
board.BOARD.running = True
import costs  # noqa: E402
costs.scan_now()   # the spend index (real transcripts, read only; cache/costs.json makes it quick after the first time)
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{srv.server_address[1]}/'

with sync_playwright() as pw:
    browser = None
    for ch in ('msedge', 'chrome'):
        try:
            browser = pw.chromium.launch(channel=ch, args=['--use-angle=d3d11', '--ignore-gpu-blocklist'])
            break
        except Exception:  # noqa: BLE001
            continue
    if browser is None:
        browser = pw.chromium.launch()
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    errors = []
    page.on('console', lambda m: m.type == 'error' and errors.append(m.text))
    page.on('pageerror', lambda e: errors.append(str(e)))
    # a Start that slipped through must never open a real tab: refuse every launch, login and driver POST
    page.route('**/api/launch', lambda r: r.fulfill(status=418, body='{"error": "test: no launch"}') if r.request.method == 'POST' else r.continue_())
    page.route('**/api/login', lambda r: r.fulfill(status=418, body='{"error": "test: no login"}'))
    page.route('**/api/driver', lambda r: r.fulfill(status=418, body='{"error": "test: no driver"}'))

    page.goto(url)
    page.wait_for_selector('.arow', timeout=20000)
    slots = server.status()['slots']
    check('Agents is the first tab and opens by default', page.locator('.tabs button').first.inner_text().strip().startswith('Agents')
          and page.locator('.tabs button.on').inner_text().strip().startswith('Agents'))
    first = page.evaluate('document.querySelector("main").firstElementChild.className')
    check('workspace first: the Agents block is the first thing under the header', 'agents-tab' in first, first)
    head_b = page.evaluate('document.querySelector(".top").getBoundingClientRect().bottom')
    term_t = page.evaluate('document.querySelector(".term").getBoundingClientRect().top')
    check('the terminal starts right under the header', 0 <= term_t - head_b <= 40, (head_b, term_t))
    # owner 4 Dec 2026: no left column; the workspace takes the width, New agent opens over it
    check('no left column: the terminal takes the whole width of the page',
          page.locator('.side').count() == 0 and page.evaluate(
              'document.querySelector(".term").getBoundingClientRect().width >= document.querySelector("main").getBoundingClientRect().width - 60'))
    check('the corner planet is gone', page.locator('.corner').count() == 0)
    page.click('.term .at-new')
    page.wait_for_selector('.na[role="dialog"]', timeout=5000)
    # account2 has the most left, so a first-option default would not pass this
    rec = (server.state().get('recommended') or {}).get('id')
    check('New agent: profiles, and the recommended account preselected',
          rec == 'account2' and page.locator('.na select').first.locator('option').count() >= 1 and
          page.locator('.na select').nth(1).input_value() == rec, (rec, page.locator('.na select').nth(1).input_value()))
    check('New agent: every account choice says its state',
          all(' · ' in page.locator('.na select').nth(1).locator('option').nth(i).inner_text()
              for i in range(page.locator('.na select').nth(1).locator('option').count())),
          page.locator('.na select').nth(1).inner_text())
    check('New agent: the folder box has Browse, Start is a button', page.locator('.na .browse').count() == 1
          and page.locator('.na button[type="submit"]').count() == 1)
    page.keyboard.press('Escape')
    page.wait_for_timeout(200)
    check('Escape closes New agent', page.locator('.na').count() == 0)

    # TASK-721: both accounts nearly spent, so none is recommended
    used(one, 99)
    used(two, 99)
    check('none recommended: the made-up accounts give no recommendation', server.state().get('recommended') is None,
          server.state().get('recommended'))
    page.reload()
    page.wait_for_selector('.arow', timeout=20000)
    page.click('.term .at-new')
    page.wait_for_selector('.na select option[value="account1"]', state='attached', timeout=10000)
    pick = page.locator('.na select').nth(1)
    shown = lambda: pick.evaluate('s => s.selectedOptions[0]?.textContent || ""')
    go = page.locator('.na button[type="submit"]')
    check('New agent, none recommended: no account preselected, Start waits',
          pick.input_value() == '' and shown() == 'Pick an account' and go.is_disabled(),
          (pick.input_value(), shown(), go.is_disabled()))
    pick.select_option('account1')
    check('New agent, none recommended: picking the first account enables Start',
          pick.input_value() == 'account1' and not go.is_disabled(), (pick.input_value(), go.is_disabled()))
    page.keyboard.press('Escape')

    def sheet_pick():
        """The Start sheet, opened the way a plug-in opens it: (its account value, the words shown)."""
        page.wait_for_selector('.term iframe', timeout=20000)
        page.wait_for_timeout(500)
        frame = next(f for f in page.frames if f.url.startswith(fake_url))
        frame.wait_for_function('window.got && window.got.accounts', timeout=10000)
        frame.evaluate("hub.send('sheet', {card: 1, kind: 'work'})")
        page.wait_for_selector('.sheet select', timeout=10000)
        sel = page.locator('.sheet select').first
        got = sel.input_value(), sel.evaluate('s => s.selectedOptions[0]?.textContent || ""')
        page.click('.sheet-actions button:has-text("Cancel")')
        return got

    got = sheet_pick()
    check('Start sheet, none recommended: no account preselected, the hub picks', got == ('', 'Let the hub pick'), got)
    used(one, 40)
    used(two, 10)
    page.reload()
    page.wait_for_selector('.arow', timeout=20000)
    got = sheet_pick()
    check('Start sheet: the recommended account preselected', got[0] == 'account2', got)
    check('no Needs you in the header', page.locator('.needs-btn').count() == 0 and 'Needs you' not in page.inner_text('.top'),
          page.inner_text('.top'))
    page.click('button.clock')
    page.wait_for_selector('.sky .sky-big', timeout=10000)
    check('the clock opens the owner\'s sky, with the number of finished cards',
          page.inner_text('.sky-big').strip().isdigit(), page.inner_text('.sky-big'))
    page.keyboard.press('Escape')
    check('Escape closes the sky', page.locator('.sky').count() == 0)
    page.goto(url + '#no-such-tab')
    page.wait_for_function("!location.hash", timeout=15000)
    check('an unknown #tab falls back to Agents', page.locator('.tabs button.on').inner_text().strip().startswith('Agents'),
          page.locator('.tabs button.on').inner_text())
    page.goto(url)
    page.wait_for_selector('.arow', timeout=20000)
    check('Accounts below the workspace: one row per slot, each with Log in, no Start here',
          page.locator('.arow').count() == len(slots) and page.locator('.arow button:has-text("Log in")').count() == len(slots)
          and page.locator('button:has-text("Start here")').count() == 0)
    check('each account row names its plan end', all('Plan ends' in page.locator('.arow').nth(i).inner_text() or 'No plan end' in page.locator('.arow').nth(i).inner_text() for i in range(len(slots))))
    # TASK-785: the Refresh button
    ok_ids = [s['id'] for s in slots if s['login_state'] == 'ok']
    press = page.locator('.acc-refresh')
    check('Accounts: a Refresh button', press.count() == 1 and press.inner_text().strip() == 'Refresh')
    if press.count() and ok_ids:
        i = [s['id'] for s in slots].index(ok_ids[0])
        row = page.locator('.arow').nth(i)
        press.click()
        page.wait_for_selector('.acc-refresh:disabled', timeout=5000)
        check('while it asks: the button says so and cannot be pressed again', 'Refreshing' in press.inner_text())
        page.click('.term .at-new')
        check('while it asks: the page stays usable', page.locator('.na[role="dialog"]').count() == 1)
        page.keyboard.press('Escape')
        if shots:
            page.locator('section[aria-labelledby="acc-h"]').screenshot(path=str(shots / 'accounts-refreshing.png'))
        answer.set()
        page.wait_for_selector('.acc-refresh:not(:disabled)', timeout=20000)
        page.wait_for_function(f"document.querySelectorAll('.arow')[{i}].innerText.includes('89%')", timeout=10000)
        text = row.inner_text()
        check('after it: the new percentages and when they came', '89%' in text and '78%' in text and 'Updated just now' in text, text)
        if shots:
            page.locator('section[aria-labelledby="acc-h"]').screenshot(path=str(shots / 'accounts-after.png'))
        later = browser.new_page(viewport={'width': 1440, 'height': 1000})
        later.clock.install()
        later.goto(url)
        later.wait_for_selector('.arow', timeout=20000)
        later.clock.fast_forward('04:00')
        later.wait_for_timeout(500)
        text = later.locator('.arow').nth(i).inner_text()
        check('the age keeps counting up between presses', 'min ago' in text, text)
        later.close()
    check('no old Agent terminals or Accounts tab', page.locator('.tabs button:has-text("Agent terminals"), .tabs button:has-text("Accounts")').count() == 0)

    page.wait_for_timeout(1500)
    drv = page.locator('details.driver')
    if drv.count():
        check('Drivers: one line each, all closed', drv.count() == page.locator('details.driver:not([open])').count())
        drv.first.locator('summary').click()
        check('Drivers: a click opens the details', drv.first.get_attribute('open') is not None)
        drv.first.locator('summary').click()
    else:
        check('Drivers: none to show (skipped)', True)

    # the plug-in contract, through the fake plug-in in the terminal's place
    page.wait_for_selector('.term iframe', timeout=20000)
    fr = page.frame_locator('.term iframe')
    fake_frame = next(f for f in page.frames if f.url.startswith(fake_url))
    got = None
    for _ in range(50):
        got = fake_frame.evaluate('window.got')
        if got.get('accounts'):
            break
        page.wait_for_timeout(100)
    acc = got.get('accounts') or []
    check("the plug-in gets the accounts, then the everyday login as id '' (id, tag, colour, planet picture)",
          [a['id'] for a in acc] == [s['id'] for s in slots] + [''] and all(a.get('tag') and a.get('colour') for a in acc), acc[:1])
    check('the planet picture is an image', bool(acc) and str(acc[0].get('icon') or '').startswith('data:image/png'),
          str(acc[0].get('icon'))[:30] if acc else None)
    check('and whether it is shown', got.get('shown') is True, got)
    fake_frame.evaluate(f"hub.send('open', {{id: '1', name: 'x', account: '{slots[-1]['id']}', alive: true}})")
    page.wait_for_selector('.term.lit', timeout=5000)
    lit = lambda: page.evaluate('document.querySelector(".term").style.getPropertyValue("--acc")')
    check("an 'open' message lights the terminal's edge in that account's colour", lit() == slots[-1].get('colour', '#5cc8ff'), lit())
    page.evaluate(f"window.postMessage({{hub: 1, type: 'open', data: {{id: '2', name: 'y', account: '{slots[0]['id']}'}}}}, '*')")
    page.wait_for_timeout(300)
    check('a message not from the plug-in frame is ignored', lit() == slots[-1].get('colour', '#5cc8ff'), lit())
    fake_frame.evaluate("hub.send('tab', 'backlog')")
    page.wait_for_timeout(300)
    check("a message the plug-in does not 'give' is ignored", page.locator('.tabs button.on').inner_text().strip().startswith('Agents'))
    fake_frame.evaluate("hub.send('open', null)")
    page.wait_for_timeout(300)
    check('no open tab: the edge is not lit', page.locator('.term.lit').count() == 0)
    if shots:
        page.screenshot(path=str(shots / 'page-agents.png'), full_page=True)

    page.click('.tabs button:has-text("Backlog")')
    page.wait_for_selector('.bl-side .summary', timeout=20000)
    page.wait_for_timeout(300)
    check('Backlog: no Needs you section', 'needs you' not in page.inner_text('main').lower(), page.inner_text('main')[:200])
    check('Backlog: the hidden Agents tab keeps the plug-in frame', page.locator('.agents-tab.away iframe').count() == 1)
    shown = None
    for _ in range(20):
        shown = fake_frame.evaluate('window.got.shown')
        if shown is False:
            break
        page.wait_for_timeout(100)
    check("the plug-in hears it is hidden ('shown' false)", shown is False, shown)
    check('Backlog: the address says #backlog', page.url.endswith('#backlog'))
    first = page.evaluate('document.querySelector(".bl-side > :not(.galaxy-bg)").className')
    check('Backlog: the summary line comes first (no tiles, no stage)', 'summary' in first
          and page.locator('.tiles, .stage, .stage-box').count() == 0, first)
    check('Backlog: the galaxy is the full-window background in dark',
          page.evaluate('(() => { const c = document.querySelector(".galaxy-bg"); if (!c) return false;'
                        ' const r = c.getBoundingClientRect(); return getComputedStyle(c).position === "fixed"'
                        ' && r.width === innerWidth && r.height === innerHeight })()'))
    side = page.locator('.bl-side').bounding_box()
    frame = page.locator('.bl-board iframe').bounding_box()
    check('Backlog: the stats are a left sidebar, the board is beside it and takes the rest',
          side['x'] < frame['x'] and side['width'] <= 320 and frame['width'] > 900 and abs(side['y'] - frame['y']) < 4, (side, frame))
    check('Backlog: the board frame is the board from /api/board', page.get_attribute('.bl-board iframe', 'src') == board.BOARD.url)
    check("Backlog: the hub's own card lists are gone", page.locator('#wait-h, #ready-h, .crow').count() == 0)
    check('Backlog: every stat is in the sidebar', all(page.locator(f'.bl-side h3:has-text("{h}")').count() == 1 for h in
          ('Spend, 7 days', 'Open cards', 'Created', 'Open by status', 'Open by label', 'Untouched longest')))
    page.click('.bl-side .at-fold')   # TASK-822: the stats fold away and the board gets their width
    wide = page.locator('.bl-board iframe').bounding_box()
    check('Backlog: the stats fold to a strip and the board gets the width', page.locator('.bl-side .stat').count() == 0
          and page.locator('.bl-side').bounding_box()['width'] <= 40 and wide['width'] > frame['width'] + 250, (frame, wide))
    check('Backlog: the fold is kept for the next load', page.evaluate('localStorage.getItem("hubStatsFolded")') == '1')
    page.click('.bl-side .at-fold')
    check('Backlog: the same button brings the stats back', page.locator('.bl-side .summary').count() == 1
          and page.locator('.bl-board iframe').bounding_box()['width'] == frame['width']
          and page.evaluate('localStorage.getItem("hubStatsFolded")') is None)
    page.frame_locator('.bl-board iframe').locator('body').evaluate('e => e.dataset.kept = "1"')
    board.BOARD.running = False
    page.wait_for_selector('.bl-board-off', timeout=15000)
    board.BOARD.running = True
    page.wait_for_selector('.bl-board-off', state='detached', timeout=15000)
    check('Backlog: a board that stops and comes back keeps the frame',
          page.frame_locator('.bl-board iframe').locator('body').get_attribute('data-kept') == '1')
    if shots:
        page.screenshot(path=str(shots / 'page-backlog.png'))

    page.click('.tabs button:has-text("To-do")')
    page.wait_for_selector('.todo-part', timeout=20000)
    check('To-do: no Needs you section', 'needs you' not in page.inner_text('main').lower())
    before = server.TODO.read_text(encoding='utf-8')
    box = page.locator('.todo-item input[type=checkbox]').first
    was = box.is_checked()
    box.click()
    page.wait_for_timeout(800)
    after = server.TODO.read_text(encoding='utf-8')
    check('To-do: a tick writes the copy of TODO.md', after != before and box.is_checked() != was)
    page.locator('.todo-item input[type=checkbox]').first.click()
    page.wait_for_timeout(800)
    check('To-do: ticking again restores it', server.TODO.read_text(encoding='utf-8') == before)

    theme = page.evaluate('document.documentElement.dataset.theme')
    page.click('.top-right button:has-text("theme")')
    check('the theme button switches dark <-> light', page.evaluate('document.documentElement.dataset.theme') != theme)
    page.click('.tabs button:has-text("Backlog")')
    page.wait_for_selector('.bl-side .summary', timeout=20000)
    check('Backlog: coming back to the tab, the board is as it was left',
          page.frame_locator('.bl-board iframe').locator('body').get_attribute('data-kept') == '1')
    check('Backlog in light: no galaxy, plain panels', page.locator('.galaxy-bg').count() == 0)
    page.set_viewport_size({'width': 960, 'height': 1000})
    wide = page.evaluate('document.documentElement.scrollWidth')
    check('Backlog at half screen (960): nothing wider than the window', wide <= 960, wide)
    spend = page.locator('.stat:has(h3:has-text("Spend, 7 days"))')
    check('Backlog: the Spend panel shows dollars per account', spend.count() == 1 and '$' in spend.inner_text(),
          spend.inner_text() if spend.count() else 'no panel')

    page.set_viewport_size({'width': 960, 'height': 1000})
    page.click('.tabs button:has-text("Agents")')
    page.wait_for_selector('.arow')
    wide = page.evaluate('document.documentElement.scrollWidth')
    check('half screen (960): nothing wider than the window', wide <= 960, wide)
    w = browser.new_page()
    w.goto(url + '?watch=1')
    w.wait_for_selector('.term iframe', timeout=20000)
    src = w.get_attribute('.term iframe', 'src')
    check('?watch=1 is passed on to the framed plug-in page (shots and tests only watch)', src.endswith('watch=1') and fake_url in src, src)
    w.close()

    # Alerts: the title counts Needs you; with alerts on, a NEW item is a notification once, a reload repeats nothing
    fake_note = """
      window.__notes = [];
      window.Notification = class { constructor(t, o) { window.__notes.push([t, o && o.body]) } close() {} };
      window.Notification.permission = 'granted';
      window.Notification.requestPermission = () => Promise.resolve('granted');
    """
    ctx = browser.new_context(viewport={'width': 1440, 'height': 1000})
    ctx.add_init_script(fake_note)
    a = ctx.new_page()
    a.route('**/api/launch', lambda r: r.fulfill(status=418, body='{}') if r.request.method == 'POST' else r.continue_())
    a.goto(url)
    a.wait_for_selector('.arow', timeout=20000)
    n_need = len(server.state().get('needs_you') or [])
    title = f'({n_need}) Hub' if n_need else 'Hub'
    try:  # index.html's title is the same "Hub" (VITE_TITLE), so wait for the counted one itself
        a.wait_for_function('t => document.title === t', arg=title, timeout=20000)
    except Exception:
        pass
    check('the tab title carries the Needs you count', a.title() == title, a.title())
    check('the first reading ever announces nothing (no burst of old news)', a.evaluate('window.__notes.length') == 0,
          a.evaluate('window.__notes'))
    if n_need:
        # pretend one item is new: forget it, then reload; alerts are on (permission granted, not switched off)
        a.evaluate("""() => { const s = JSON.parse(localStorage.getItem('hub-alerts-seen')); localStorage.setItem('hub-alerts-seen', JSON.stringify(s.slice(1))) }""")
        a.reload()
        a.wait_for_function('window.__notes.length > 0', timeout=20000)
        notes = a.evaluate('window.__notes')
        check('a new Needs you item is one desktop notification', len(notes) == 1, notes)
        a.reload()
        a.wait_for_selector('.arow', timeout=20000)
        a.wait_for_timeout(1500)
        check('a reload announces nothing again', a.evaluate('window.__notes.length') == 0, a.evaluate('window.__notes'))
    check('the header has the alerts switch, on', a.locator('.top button[aria-pressed="true"]:has-text("Alerts on")').count() == 1)
    ctx.close()

    # the galaxy keeps drawing when live work arrives (4 Dec 2026: the scene rebuilt on the same canvas after its context
    # was given up, and stayed black): agents on a card and a running driver are injected into /api/state
    def live_state(route):
        r = route.fetch()
        d = r.json()
        d['on_card'] = {'653': [{'account': 'account1', 'label': 'Account 1', 'at': '2026-12-04 10:00:00'}]}
        for x in d.get('drivers') or []:
            x['state'] = 'running'
        route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, 'content-type': 'application/json'})
    g = browser.new_page(viewport={'width': 1440, 'height': 900})
    g.route('**/api/state', live_state)
    g.goto(url + '?watch=1#backlog')
    g.wait_for_selector('.bl-side .summary', timeout=30000)
    g.wait_for_function('document.querySelector(".galaxy-bg")?.dataset.agents === "1"', timeout=30000)
    g.wait_for_timeout(1000)
    lost = g.evaluate("(() => { const c = document.querySelector('.galaxy-bg'); const x = c.getContext('webgl2') || c.getContext('webgl'); return x ? x.isContextLost() : null })()")
    check('the galaxy still draws after live work arrives (an agent satellite, a driver ring)', lost is False or lost is None, lost)
    g.close()
    errors = [e for e in errors if '418' not in e and 'WebGL' not in e]   # headless may have no WebGL: the page skips the 3D
    check('no console errors', not errors, errors[:3])
    browser.close()

srv.shutdown()
fsrv.shutdown()
print(f'hub page tests: {fails} failed')
sys.exit(1 if fails else 0)
