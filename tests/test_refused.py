"""TASK-725 UNUSABLE-ACCOUNT-PICKED: an account Claude Code refuses ("can't use your Claude subscription") is not
recommended, not started on and not given a driver, whatever its last usage numbers say; the page says so instead of
the old percentages, and it clears itself once any session on it answers again.
The rule itself is the Fallout accounts.py refused() (loaded by path, env HUB_ACCOUNTS; its own cases are in
fallout tools/tests/test_accounts.py). Account folders and session logs are temp files here; no terminal opens.
  py -3 F:/development/hub/tests/test_refused.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import drivers  # noqa: E402
import launch  # noqa: E402
import server  # noqa: E402

NOW = datetime.now(timezone.utc)
tmp = Path(tempfile.mkdtemp(prefix='hub-refused-'))
fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def refusal_of(call, *args, **kw):
    """The words call refuses with, or None when it goes through."""
    try:
        call(*args, **kw)
    except (launch.LaunchError, drivers.DriverError) as e:
        return str(e)
    return None


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%S.000Z')


def refused_line(minutes):   # the fields Claude Code 2.1 writes (seen 10 Dec 2026)
    return {'type': 'assistant', 'timestamp': ago(minutes), 'error': 'oauth_org_not_allowed', 'isApiErrorMessage': True,
            'apiErrorStatus': 403, 'apiErrorCode': 'oauth_not_allowed_for_organization',
            'message': {'model': '<synthetic>', 'content': [{'type': 'text', 'text': "Claude Code can't use it"}]}}


def answer_line(minutes):
    return {'type': 'assistant', 'timestamp': ago(minutes), 'message': {'model': 'claude-haiku-5-5', 'content': []}}


def log(folder, name, line):
    p = Path(folder) / 'projects' / 'F--x' / f'{name}.jsonl'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(line) + '\n', encoding='utf-8')


def folder(name, email, used):
    """A logged-in config folder with that % used in both windows."""
    f = tmp / name
    f.mkdir()
    (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': email}}), encoding='utf-8')
    rl = {k: {'used_percentage': used, 'resets_at': (NOW + d).timestamp()}
          for k, d in (('five_hour', timedelta(hours=2)), ('seven_day', timedelta(days=4)))}
    (f / 'usage-latest.json').write_text(json.dumps({'at': NOW.isoformat(), 'rate_limits': rl}), encoding='utf-8')
    return f


# account1 has the most usage left (so it would be recommended) and Claude Code refuses it
bad, good, other = folder('a1', 'a@x', 0), folder('a2', 'b@x', 40), tmp / 'everyday'
other.mkdir()
(other / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': 'a@x'}}), encoding='utf-8')
log(bad, 's1', refused_line(10))
log(good, 's1', answer_line(10))
reg = tmp / 'accounts.json'
reg.write_text(json.dumps({'also_read': [str(other)], 'slots': [
    {'id': f'account{i}', 'label': f'Account {i}', 'folder': str(f), 'email': e, 'driver_flag': f'-Account {i}'}
    for i, f, e in ((1, bad, 'a@x'), (2, good, 'b@x'))]}), encoding='utf-8')

launch.PROFILES = HUB / 'profiles.json'
launch.HELD = tmp / 'held.json'
launch.LOG = tmp / 'launch.log'

st = server.status(NOW, reg)
a1, a2 = st['slots']
check('the refused slot: login_state REFUSED, an alarm that says how to get it back',
      a1['login_state'] == 'REFUSED' and any('Claude Code refuses' in a and 'send one message' in a for a in a1['alarms']),
      (a1['login_state'], a1['alarms']))
check('the refused slot shows no old percentages', a1['five']['left'] is None and a1['week']['left'] is None,
      (a1['five'], a1['week']))
check('the refused slot is out of the pool and burns nothing', a1.get('state') == 'off' and not a1['burn']
      and not a1.get('clean'), (a1.get('state'), a1['burn'], a1.get('clean')))
check('the other slot is untouched', a2['login_state'] == 'ok' and a2['five']['left'] == 60 and not a2['alarms'], a2)
check('recommend skips it, though it has the most left', (st['recommended'] or {}).get('id') == 'account2',
      st['recommended'])
check('an agent start picks the other one, new and running work alike',
      launch.best_slot(st['slots']) == 'account2' and launch.best_slot(st['slots'], True) == 'account2',
      (launch.best_slot(st['slots']), launch.best_slot(st['slots'], True)))
why = refusal_of(launch.build, {'account': 'account1', 'folder': str(tmp)}, st, run_dir=tmp / 'runs')
check('a start that names it is refused with the reason', why and 'Claude Code refuses' in why and 'Log in' in why, why)
# a driver wants the real slot folder names (it only compares paths: nothing is read or written there)
home = {'slots': [dict(s, folder=str(Path.home() / f'.claude-{s["id"]}')) for s in st['slots']]}
why = refusal_of(drivers.command, {'card': '1', 'op': 'start', 'account': 'account1'}, home)
check('a driver is not started on it', why and 'REFUSED' in why, why)
try:
    aid = drivers.command({'card': '1', 'op': 'start'}, home)[1]
except drivers.DriverError as e:
    aid = str(e)
check('a driver with no account named goes to the other one', aid == 'account2', aid)
check('Log in still opens on it (that is how it comes back)',
      refusal_of(launch.login_build, {'account': 'account1'}, st) is None)
got = [i for i in server.needs_you(st, {'waiting_on_you': []}, {'decisions': []}) if i['kind'] == 'login']
check('Needs you says Claude Code refuses it, with Log in',
      len(got) == 1 and got[0]['account'] == 'account1' and 'Claude Code refuses it' in got[0]['text']
      and got[0]['actions'] == ['login'], got)

# every account refused: nothing is started, the report says why per account
log(good, 's2', refused_line(1))
st = server.status(NOW, reg)
why = refusal_of(launch.build, {'folder': str(tmp)}, st, run_dir=tmp / 'runs')
check('all refused: nothing recommended, the start is HELD and names the refusal',
      st['recommended'] is None and why and why.startswith('HELD') and why.count('Claude Code refuses') == 2, why)

# it clears itself: a real answer on that login, here from an also_read folder logged in as the same account
log(other, 's3', answer_line(2))
st = server.status(NOW, reg)
a1 = st['slots'][0]
check('a later real answer on the same login brings it back with its numbers',
      a1['login_state'] == 'ok' and a1['five']['left'] == 100 and (st['recommended'] or {}).get('id') == 'account1',
      (a1['login_state'], a1['five'], st['recommended']))

# the hub works without the Fallout rule (accounts.py missing, or older than refused()): no account is called refused
log(bad, 's4', refused_line(0))
old = tmp / 'old_accounts.py'
old.write_text('X = 1\n', encoding='utf-8')
broken = tmp / 'broken_accounts.py'
broken.write_text('def (:\n', encoding='utf-8')
for path, what in ((tmp / 'nothere.py', 'a missing'), (old, 'an older'), (broken, 'a broken')):
    server.ACCOUNTS_PY = path
    try:
        a1 = server.status(NOW, reg)['slots'][0]
        got = a1['login_state']
    except Exception as e:  # noqa: BLE001
        got = f'{type(e).__name__}: {e}'
    check(f'{what} accounts.py: the page still works, the slot is ok', got == 'ok', got)

print(f'{"OK" if not fails else "FAILED"}: {fails} fail(s)')
sys.exit(1 if fails else 0)
