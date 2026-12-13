"""Tests for costs.py (spend per card from transcripts): fake account folders with hand-written transcripts, never the
real ones. Checks: a message written as several lines counts once, a file is read again only from where it ended
(and whole again when it shrank), a half-written last line waits, a session finds its card by branch, folder, hub
launch or driver run, subagent files follow their session, the summary splits by day, account and card, and the
price is token_spend.py's formula.
  py -3 F:/development/hub/tests/test_costs.py
"""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import costs  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


TABLE = {'opus': (4.0, 20.0, 0.20), 'sonnet': (2.0, 10.0, 0.10), 'haiku': (0.10, 0.50, 0.01)}
TODAY = datetime.now().strftime('%Y-%m-%d')
OLD = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')


def line(**k):
    return json.dumps(k) + '\n'


def asst(mid, day, model='claude-opus-5-5', inp=1000, out=100, branch='main', cwd='F:\\x', **extra):
    return line(type='assistant', timestamp=f'{day}T10:00:00.000Z', cwd=cwd, gitBranch=branch,
                message={'id': mid, 'model': model, 'usage': {'input_tokens': inp, 'output_tokens': out,
                                                                'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0}},
                **extra)


with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    acc = root / 'acc1'
    proj = acc / 'projects' / 'F--x'
    proj.mkdir(parents=True)
    # session A: on the branch of card 632, one message written as three lines, one more message, a cost-state
    a = proj / 'aaaa.jsonl'
    a.write_text(line(type='user', cwd='F:\\x', gitBranch='HEAD', timestamp=f'{TODAY}T09:59:00.000Z')
                 + asst('m1', TODAY, branch='fleet/task-632-b') * 3
                 + asst('m2', TODAY, model='claude-sonnet-5-5', branch='fleet/task-632-b')
                 + line(type='cost-state', totalLinesAdded=12, totalLinesRemoved=3), encoding='utf-8')
    # its subagent: no branch of its own, belongs to A's card
    sub = proj / 'aaaa' / 'subagents'
    sub.mkdir(parents=True)
    (sub / 'agent-1.jsonl').write_text(asst('s1', TODAY, model='claude-haiku-5-5', branch='HEAD'), encoding='utf-8')
    # session B: a worktree folder names card 654; an old day
    b = proj / 'bbbb.jsonl'
    b.write_text(asst('b1', OLD, cwd='F:\\development\\orca-worktrees\\fallout\\task-654-a'), encoding='utf-8')
    # session C: started by the hub on card 700 (launch.log), plain folder and branch
    c = proj / 'cccc.jsonl'
    start = datetime.now().replace(microsecond=0)
    z = start.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')   # transcripts write UTC with a Z
    c.write_text(line(type='user', cwd='F:\\development\\fallout', timestamp=z)
                 + asst('c1', TODAY, cwd='F:\\development\\fallout').replace(f'{TODAY}T10:00:00.000Z', z), encoding='utf-8')
    # session D: a driver run lists it (out/agents/driver-646-x/state.json)
    d = proj / 'dddd.jsonl'
    d.write_text(asst('d1', TODAY, cwd='F:\\development\\fallout'), encoding='utf-8')
    # session E: no card at all
    e = proj / 'eeee.jsonl'
    e.write_text(asst('e1', TODAY, cwd='C:\\Users\\me'), encoding='utf-8')

    log = root / 'launch.log'
    log.write_text(line(at=start.strftime('%Y-%m-%d %H:%M:%S'), account='acc1', folder='F:\\development\\fallout',
                        tab='3', card=700, kind='work'), encoding='utf-8')
    agents = root / 'agents' / 'driver-646-fixer-1'
    agents.mkdir(parents=True)
    (agents / 'state.json').write_text(json.dumps({'session_id': 'dddd'}), encoding='utf-8')

    costs.LAUNCH_LOG = log
    costs.AGENTS = root / 'agents'
    idx = costs.refresh({'version': costs.VERSION, 'files': {}}, folders=[('acc1', acc)])
    f = idx['files']
    ra = f[str(a)]
    check('a message written as three lines counts once', ra['days'][TODAY]['opus'] == [1000, 100, 0, 0, 0],
          ra['days'][TODAY])
    check('each model family is kept apart', ra['days'][TODAY].get('sonnet') == [1000, 100, 0, 0, 0], ra['days'][TODAY])
    check('lines changed come from the cost-state line', ra.get('lines') == [12, 3], ra.get('lines'))
    check('by branch: fleet/task-632-b is card 632', (ra['card'], ra['how']) == (632, 'branch'), (ra['card'], ra['how']))
    rs = f[str(sub / 'agent-1.jsonl')]
    check('a subagent file follows its session to card 632', rs['card'] == 632 and rs['sub'], (rs['card'], rs['sub']))
    rb = f[str(b)]
    check('by folder: a task-654-a worktree is card 654', (rb['card'], rb['how']) == (654, 'folder'), (rb['card'], rb['how']))
    # TASK-686: card worktrees moved to F:\development\worktrees\<project>\task-<n>; old records keep the old roots
    for cwd, want in ((r'F:\development\worktrees\fallout\task-686', 686), (r'F:\development\worktrees\hub\task-655-b3', 655),
                      (r'F:\development\orca-worktrees\fallout\task-654-a', 654), (r'F:\development\hub-worktrees\task-676', 676)):
        check(f'by folder: {cwd} is card {want}', costs.card_from({'cwd': cwd}) == (want, 'folder'), costs.card_from({'cwd': cwd}))
    rc = f[str(c)]
    check('by hub launch: same account and folder, started within 3 minutes', (rc['card'], rc['how']) == (700, 'hub'),
          (rc['card'], rc['how'], rc.get('start')))
    rd = f[str(d)]
    check('by driver run: the session id in out/agents/driver-646-*/state.json', (rd['card'], rd['how']) == (646, 'agent'),
          (rd['card'], rd['how']))
    check('no card: none is made up', f[str(e)]['card'] is None)

    # incremental: append a message and half a line; only the new part is read, the half line waits
    off = ra['off']
    with open(a, 'a', encoding='utf-8') as fh:
        fh.write(asst('m3', TODAY, branch='fleet/task-632-b'))
        fh.write('{"type":"assistant","message":{"id":"m4"')
    idx = costs.refresh(idx, folders=[('acc1', acc)])
    ra = idx['files'][str(a)]
    check('an appended message is added once', ra['days'][TODAY]['opus'] == [2000, 200, 0, 0, 0], ra['days'][TODAY])
    check('a half-written last line is not read yet', ra['off'] < a.stat().st_size and ra['off'] > off, (off, ra['off']))
    with open(a, 'a', encoding='utf-8') as fh:
        fh.write(',"model":"claude-opus-5-5","usage":{"input_tokens":5,"output_tokens":5}},"timestamp":"' + TODAY + 'T11:00:00Z"}\n')
    idx = costs.refresh(idx, folders=[('acc1', acc)])
    check('once the line is whole it counts', idx['files'][str(a)]['days'][TODAY]['opus'] == [2005, 205, 0, 0, 0],
          idx['files'][str(a)]['days'][TODAY])
    # a file that shrank is read again from the start
    e.write_text(asst('e2', TODAY, inp=7, out=7, cwd='C:\\Users\\me'), encoding='utf-8')
    idx = costs.refresh(idx, folders=[('acc1', acc)])
    check('a file that shrank is read again, whole', idx['files'][str(e)]['days'][TODAY]['opus'] == [7, 7, 0, 0, 0],
          idx['files'][str(e)]['days'][TODAY])
    # a file that is gone leaves the index
    b.unlink()
    idx = costs.refresh(idx, folders=[('acc1', acc)])
    check('a deleted transcript leaves the index', str(b) not in idx['files'])

    s = costs.summary(idx, TABLE)
    by = {c['card']: c for c in s['cards']}
    exp632 = (2005 * 4 + 205 * 20 + 1000 * 2 + 100 * 10 + 1000 * 0.10 + 100 * 0.50) / 1e6
    check('card price = token_spend formula over its sessions and subagents', abs(by[632]['usd'] - round(exp632, 2)) < 0.006,
          (by[632], exp632))
    check('card 632: one session (the subagent is part of it), lines added/removed', by[632]['sessions'] == 1
          and (by[632]['lines_added'], by[632]['lines_removed']) == (12, 3), by[632])
    check('cards 700 and 646 are there; the card-less session is not', 700 in by and 646 in by and None not in by, list(by))
    check('the account has today, 7 days and all', set(s['accounts']['acc1']) >= {'usd_today', 'usd_week', 'usd_all'},
          s['accounts'])
    check('14 days, the last one today', len(s['days']) == 14 and s['days'][-1]['day'] == TODAY, s['days'][-1])
    check('without a price table: tokens still, dollars unknown', costs.summary(idx, None)['cards'][0]['usd'] is None
          and costs.summary(idx, None)['cards'][0]['tokens'] > 0)

    # cache file round trip
    costs.CACHE = root / 'cache' / 'costs.json'
    costs.save_index(idx)
    check('the index is saved and read back', costs.load_index()['files'].keys() == idx['files'].keys())

check('the real price table loads from token_spend.py (when the Fallout tools are there)',
      costs.prices() is None or 'opus' in costs.prices()[0], costs.prices())
print(f'hub costs tests: {fails} failed')
sys.exit(1 if fails else 0)
