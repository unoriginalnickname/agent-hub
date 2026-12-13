"""Tests for the hub's plug-in contract (TASK-656): a tool plugs in with one file in the plug-in folder, no hub code change.
A fake tool (a tiny local page with a state file holding its port and token) is plugged in, stopped, and removed again.
  py -3 F:/development/hub/tests/test_plugins.py
"""
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import server  # noqa: E402

fails = 0
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


class FakeTool(BaseHTTPRequestHandler):
    """A tool that knows nothing of the hub: a page and a ping that names the app."""
    app = 'fake_tool'

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({'app': self.app}).encode() if self.path.startswith('/api/ping') else b'<p>fake tool</p>'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start(handler):
    s = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def get(base, host=None):
    req = urllib.request.Request(base + '/api/plugins', headers={'Host': host} if host else {})
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def listed(base):
    code, d = get(base)
    return d['plugins'] if code == 200 and isinstance(d, dict) else []


def one(base, pid):
    return next((p for p in listed(base) if p['id'] == pid), None)


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
    root = Path(t)
    folder = root / 'plugins'
    folder.mkdir()
    server.PLUGINS = folder
    hub = start(server.Handler)
    hport = hub.server_address[1]
    base = f'http://127.0.0.1:{hport}'
    tool = start(FakeTool)
    state = root / 'tool-state.json'
    state.write_text(json.dumps({'port': tool.server_address[1], 'token': 'abc123'}), encoding='utf-8')

    code, d = get(base)
    check('empty plug-in folder: 200 and no plug-ins', code == 200 and d == {'plugins': []}, (code, d))

    desc = {'name': 'Fake tool', 'page': 'http://127.0.0.1:{port}/?t={token}', 'state': str(state),
            'alive': 'http://127.0.0.1:{port}/api/ping', 'alive_match': {'app': 'fake_tool'},
            'start': 'py -3 fake_tool.py serve'}
    (folder / 'fake.json').write_text(json.dumps(desc), encoding='utf-8')
    p = one(base, 'fake')
    check('add: one description file and the next GET lists it, running', p is not None and p['running'], p)
    check('add: the page has the port and token from the tool\'s own state file',
          p and p['page'] == f'http://127.0.0.1:{tool.server_address[1]}/?t=abc123', p)
    check('add: name and start command come from the file', p and p['name'] == 'Fake tool'
          and p['start'] == 'py -3 fake_tool.py serve', p)

    code, d = get(base, host=f'evil.example:{hport}')
    check('token: a request naming a foreign host (DNS rebinding) gets 403 and no page', code == 403 and d is None, code)
    code, d = get(base, host=f'localhost:{hport}')
    check('token: localhost on the hub port is the hub\'s own page and is answered', code == 200, code)

    (folder / 'second.json').write_text(json.dumps(dict(desc, name='A second tool', order=-1)), encoding='utf-8')
    ids = [x['id'] for x in listed(base)]
    check('second plug-in: its file alone adds a tab, sorted by order', ids == ['second', 'fake'], ids)
    (folder / 'second.json').write_text(json.dumps(dict(desc, name='A second tool', place='agents', uses=['accounts', 'bogus', 'shown'],
                                                       gives=['open', 'run_anything'])), encoding='utf-8')
    p = one(base, 'second')
    check('contract: place, uses and gives are listed; unknown names are dropped',
          p and p['place'] == 'agents' and p['uses'] == ['accounts', 'shown'] and p['gives'] == ['open'], p)
    # TASK-676: the hub draws the terminal's tab list itself: it sends tablist/select/close, the page gives its tabs
    (folder / 'second.json').write_text(json.dumps(dict(desc, place='agents', uses=['tablist', 'select', 'close'],
                                                       gives=['tabs'])), encoding='utf-8')
    p = one(base, 'second')
    check('contract: tablist, select, close (hub -> page) and tabs (page -> hub) are known names',
          p and p['uses'] == ['tablist', 'select', 'close'] and p['gives'] == ['tabs'], p)
    (folder / 'second.json').write_text(json.dumps(dict(desc, place='top', uses='accounts')), encoding='utf-8')
    p = one(base, 'second')
    check('contract: an unknown place or a non-list is ignored', p and p['place'] is None and p['uses'] == [] and p['gives'] == [], p)
    (folder / 'second.json').unlink()
    ids = [x['id'] for x in listed(base)]
    check('second plug-in: removing its file removes the tab, no restart', ids == ['fake'], ids)

    FakeTool.app = 'something_else'
    p = one(base, 'fake')
    check('alive_match: another program on the port is not running', p and not p['running'] and p['page'] is None
          and 'not this tool' in (p['why'] or ''), p)
    FakeTool.app = 'fake_tool'

    tool.shutdown()
    tool.server_close()
    p = one(base, 'fake')
    check('stopped tool: not running, no page, and its start command is there', p and not p['running']
          and p['page'] is None and p['start'] == 'py -3 fake_tool.py serve' and p['why'], p)

    state.unlink()
    p = one(base, 'fake')
    check('no state file: not running and says why', p and not p['running'] and 'no state file' in (p['why'] or ''), p)

    (folder / 'bad.json').write_text('{"name": "Bad"}', encoding='utf-8')
    (folder / 'far.json').write_text(json.dumps({'name': 'Far', 'page': 'http://example.com/?t=x', 'start': 'x'}),
                                     encoding='utf-8')
    (folder / 'broken.json').write_text('{not json', encoding='utf-8')
    d = {x['id']: x for x in listed(base)}
    bad, far, broken = (d.get(k) or {'error': None, 'running': None, 'page': None} for k in ('bad', 'far', 'broken'))
    check('bad file: missing fields is an error, not a blank tab', 'page' in (bad['error'] or '')
          and 'start' in bad['error'] and bad['running'] is False, bad)
    check('bad file: a page off 127.0.0.1 is refused (a token never leaves this machine)',
          bool(far['error']) and far['page'] is None, far)
    check('bad file: broken JSON is an error, the other plug-ins still list', bool(broken['error']) and 'fake' in d, d)
    hub.shutdown()

shipped = server.read_json(HUB / 'plugins' / 'agent-terminals.json')
check('shipped: plugins/agent-terminals.json has name, page, start, state, alive',
      isinstance(shipped, dict) and all(shipped.get(k) for k in ('name', 'page', 'start', 'state', 'alive')), shipped)
check('shipped: the agent terminal page is on 127.0.0.1 and carries the token from server.json',
      shipped and shipped['page'].startswith('http://127.0.0.1:{port}/') and '{token}' in shipped['page'], shipped)
check('shipped: the terminal is the Agents workspace, gets the accounts, may say which tab is open',
      shipped and shipped.get('place') == 'agents' and 'accounts' in shipped.get('uses', []) and 'open' in shipped.get('gives', []), shipped)
check('shipped: the hub draws the terminal tab list (TASK-676): uses tablist, select, close; gives tabs',
      shipped and all(k in shipped.get('uses', []) for k in ('tablist', 'select', 'close')) and 'tabs' in shipped.get('gives', []), shipped)
app = '\n'.join(f.read_text(encoding='utf-8') for f in sorted((HUB / 'app' / 'src').rglob('*.ts*'))
                if '.test.' not in f.name)
check('no hub code per tool: the page names no plug-in (no agent_term, no 47598, no agent-terminals id)',
      '/api/plugins' in app and 'agent_term' not in app and '47598' not in app and "=== 'agent-terminals'" not in app
      and 'TERM_PLUGIN' not in app)

print(f'hub plug-in tests: {fails} failed')
sys.exit(1 if fails else 0)
