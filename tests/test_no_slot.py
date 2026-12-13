"""TASK-720 NO-SLOT-RELAY: running work (a relay, a handoff, a worker / reviewer / fix agent of a card that is In
Progress or Awaiting Review) may use an account's last few percent; a new card may not; nothing starts on an account
with 0 left; a refused start says what is held and until when, to the starter and under Needs you.
Accounts, cards and the held list are temp files here; no terminal opens.
  py -3 F:/development/hub/tests/test_no_slot.py
"""
import contextlib
import io
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import backlog  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402
import start  # noqa: E402

fails = 0
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
tmp = Path(tempfile.mkdtemp(prefix='hub-noslot-'))


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def guard(name, fn):
    """A check that cannot even run (a missing function, an unexpected refusal) is one FAIL, not the end of the run."""
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        check(name, False, f'{type(e).__name__}: {e}')


# the board: temp cards
CARDS = {901: 'In Progress', 902: 'Awaiting Review', 903: 'Queue', 904: 'Planned'}
backlog.cards = lambda *a, **k: [{'n': n, 'title': f'T{n} - test card', 'status': s, 'file': str(tmp / f'task-{n}.md')}
                                 for n, s in CARDS.items()]

NOW = datetime.now(timezone.utc)
SOON, LATER = NOW + timedelta(hours=3), NOW + timedelta(days=2)


def clock(at):
    return f'{server.day(at)} {at.astimezone():%H:%M}'


folders = []
for i in (1, 2, 3):
    f = tmp / f'account{i}'
    f.mkdir()
    folders.append(f)


def slot(i, five, week, login='ok', burn=()):
    return {'id': f'account{i}', 'label': f'Account {i}', 'folder': str(folders[i - 1]), 'email': f'{i}@x',
            'driver_flag': f'-Account {i}', 'login_state': login, 'seen': NOW.isoformat(), 'state': 'active',
            'five': {'left': five, 'resets_at': SOON.isoformat(), 'reset_passed': False},
            'week': {'left': week, 'resets_at': LATER.isoformat(), 'reset_passed': False}, 'burn': list(burn)}


def st(*slots):
    return {'slots': list(slots)}


LOW = st(slot(1, 0, 40), slot(2, 80, 4), slot(3, 50, 2))      # 6 Dec: every account under 5%, two of them not empty
DRY = st(slot(1, 0, 40), slot(2, 80, 0), slot(3, 50, 0))      # 0 left everywhere
FINE = st(slot(1, 0, 40), slot(2, 80, 4), slot(3, 50, 60))    # one account has real room

launch.PROFILES = HUB / 'profiles.json'
launch.RUNS = tmp / 'runs'
launch.LOG = tmp / 'launch.log'
launch.HELD = tmp / 'held.json'
launch.trust_folder = lambda config_dir, folder: 'marked'
opened = []
launch.agent_term_open = lambda name, argv, cwd, env, **kw: opened.append(name) or ('7', '')


def build(status, **req):
    req.setdefault('folder', str(tmp))
    return launch.build(req, status)


def refusal(status, **req):
    try:
        b = build(status, **req)
    except launch.LaunchError as e:
        return str(e)
    return f'NOT REFUSED: built on {b["account"]}'


def held():
    return launch.load_held() if hasattr(launch, 'load_held') else []


def start_(status, **req):
    req.setdefault('folder', str(tmp))
    return launch.launch(req, status)


def clear():
    launch.HELD.unlink(missing_ok=True)


# AC1: running work gets an account when any has room left
def relay():
    b = build(LOW, relay=True, card=901, message='go on')
    check('a relay hand-off with every account under 5% starts on the one with the most left',
          b['account'] == 'account2', b['account'])


def relay_no_card():
    b = build(LOW, relay=True, message='go on')
    check('a relay with no card (the orchestrator) starts too', b['account'] == 'account2', b['account'])


def reviewer():
    b = build(LOW, card=902, kind='review')
    check('a reviewer for a card Awaiting Review starts', b['account'] == 'account2', b['account'])


def worker():
    b = build(LOW, card=901)
    check('a worker or fix agent for a card In Progress starts', b['account'] == 'account2', b['account'])


def prefers_room():
    check('running work still takes an account with real room when there is one',
          build(FINE, relay=True, message='go on')['account'] == 'account3')


# the line: new work keeps the 5% rule
def new_card():
    why = refusal(LOW, card=903)
    check('a new card (Queue) is not started on the last few percent', why.startswith('HELD'), why)


def new_agent():
    why = refusal(LOW, message='a new job')
    check('a new agent with no card is not started on the last few percent', why.startswith('HELD'), why)


def page_rule():
    check('the page, the driver and work_queue rule is unchanged: nothing recommended under 5%',
          server.recommend(LOW['slots']) is None, server.recommend(LOW['slots']))


# never on 0 left
def dry():
    why = refusal(DRY, relay=True, card=901, message='go on')
    check('no account has anything left: a relay is held, not started', why.startswith('HELD'), why)


def named_dry():
    why = refusal(DRY, relay=True, card=901, message='go on', account='account2')
    check('-Account on an account with 0 left is refused', why.startswith('HELD'), why)


def named_dry_other_has_room():
    clear()
    try:
        start_(FINE, relay=True, message='go on', account='account1')
        why = 'NOT REFUSED'
    except launch.LaunchError as e:
        why = str(e)
    check('-Account on an empty account while another has room: refused, says to leave -Account out',
          'Account 1' in why and 'leave -Account out' in why, why)
    check('... and nothing is listed as held (another account can take it)', held() == [], held())


def named_low():
    b = build(LOW, card=903, account='account3')
    check('an explicit -Account with a few percent left is still allowed', b['account'] == 'account3', b['account'])


def short_name():
    b = build(FINE, card=903, account='3')
    check('-Account 3 means account3 (the form accounts.py prints)', b['account'] == 'account3', b['account'])


def unknown_name():
    check('an unknown account is still named as such', refusal(FINE, account='9') == "no account '9'",
          refusal(FINE, account='9'))


# AC3: the report
def message():
    why = refusal(DRY, relay=True, card=901, message='go on')
    check('the refusal names what is held and that nothing was started',
          'HELD: TASK-901 hand-off' in why and 'nothing was started' in why, why)
    check('... each account with what is empty and until when',
          'Account 1: 5 hours 0% left until ' + clock(SOON) in why
          and 'Account 2: week 0% left until ' + clock(LATER) in why, why)
    check('... and which is back first', f'Account 1, {clock(SOON)}' in why, why)


def message_login():
    why = refusal(st(slot(1, 50, 50, login='not logged in')), card=901)
    check('an account held back by its login says so', 'not logged in' in why and why.startswith('HELD'), why)


def needs():
    clear()
    before = len(opened)
    for _ in range(2):
        try:
            start_(DRY, card=902, kind='review')
        except launch.LaunchError:
            pass
    items = held()
    check('a held start is listed once, however often it is tried; no tab opened',
          len(items) == 1 and len(opened) == before, (items, len(opened) - before))
    nd = server.held_needs()
    check('Needs you shows it: kind held, the card, what and until when',
          len(nd) == 1 and nd[0]['kind'] == 'held' and nd[0]['card'] == 902 and 'TASK-902 review' in nd[0]['text']
          and clock(SOON) in nd[0]['text'], nd)
    start_(FINE, card=902, kind='review')
    check('a later start of the same work takes it off', held() == [], held())


def try_(status, **req):
    try:
        start_(status, **req)
    except launch.LaunchError:
        pass


def no_card_kept():
    clear()
    try_(DRY, relay=True, message='orchestrator: go on')
    try_(FINE, message='an unrelated small job')
    check('a held hand-off with no card stays when an unrelated new agent starts in its folder', len(held()) == 1, held())
    try_(FINE, relay=True, message='another agent: go on')
    check('... and when another agent hands off in that folder', len(held()) == 1, held())
    try_(DRY, relay=True, message='orchestrator: go on')
    check('the same hand-off tried again while held is still listed once', len(held()) == 1, held())
    try_(FINE, relay=True, message='orchestrator: go on')
    check('the same hand-off, once it starts, takes it off', held() == [], held())


def no_card_two():
    clear()
    try_(DRY, relay=True, message='agent one: go on')
    try_(DRY, relay=True, message='agent two: go on')
    check('two held hand-offs with no card in one folder are listed twice', len(held()) == 2, held())
    try_(FINE, relay=True, message='agent one: go on')
    check('... and starting one leaves the other', len(held()) == 1, held())


def most_room():
    burn = slot(1, 1, 60, burn=['week resets in 5 h with 60% unused'])
    burn['burn_next'] = {'urgency': 'soon', 'text': 'burn now'}
    b = build(st(burn, slot(2, 4, 4)), relay=True, message='go on')
    check('running work on the last percent takes the account with the most room, not the one to burn (1% v 4%)',
          b['account'] == 'account2', b['account'])


def endpoint():
    clear()
    server.status = lambda now=None, registry=None: DRY
    hub = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    port = hub.server_address[1]
    try:
        err = io.StringIO()
        start.refused = lambda *a: ''
        start.trust_everywhere = lambda *a, **k: []
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = start.main(['-Port', str(port), '-Card', '902', '-Kind', 'review', '-Folder', str(tmp)])
        check('the starter (start.py) is told: exit 1 and the HELD report on stderr',
              code == 1 and 'HELD: TASK-902 review' in err.getvalue(), (code, err.getvalue()))
        items = server.held_needs()
        check('... and the owner list has it', len(items) == 1, items)

        def post(body):
            req = urllib.request.Request(f'http://127.0.0.1:{port}/api/held-done', data=json.dumps(body).encode(),
                                         method='POST', headers={'Content-Type': 'application/json'})
            try:
                with OPENER.open(req, timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code

        code = post({'id': items[0]['need'] if items else 'x'})
        check('POST /api/held-done takes it off Needs you', code == 200 and server.held_needs() == [],
              (code, server.held_needs()))
        check('POST /api/held-done with a bad id is a 400', post({'id': 'a b;'}) == 400)
    finally:
        hub.shutdown()


for name, fn in (('relay', relay), ('relay without a card', relay_no_card), ('reviewer', reviewer), ('worker', worker),
                 ('prefers room', prefers_room), ('new card', new_card), ('new agent', new_agent),
                 ('page rule', page_rule), ('dry', dry), ('named dry', named_dry),
                 ('named dry, other has room', named_dry_other_has_room), ('named low', named_low),
                 ('short account name', short_name), ('unknown name', unknown_name), ('message', message),
                 ('message login', message_login), ('needs you', needs), ('no card kept', no_card_kept),
                 ('no card two', no_card_two), ('most room', most_room), ('endpoint', endpoint)):
    guard(name, fn)

print(f'\n{fails} failed' if fails else '\nall passed')
sys.exit(1 if fails else 0)
