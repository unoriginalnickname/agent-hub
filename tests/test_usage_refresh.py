"""TASK-785 ACCOUNTS-REFRESH: the refresh button asks Claude Code for each account's usage (claude -p /usage, free) and
the hub shows the new numbers and when they were fetched; an account that is refused, logged out or gives nothing says so
and the others still update.
Account folders, session logs and the answers are temp files and fakes here; claude is never run.
  py -3 F:/development/hub/tests/test_usage_refresh.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import server  # noqa: E402
import usage  # noqa: E402

NOW = datetime.now(timezone.utc)
tmp = Path(tempfile.mkdtemp(prefix='hub-usage-'))
usage.FETCHED = tmp / 'cache' / 'usage-fetched.json'
fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


# --- the words of /usage ---------------------------------------------------------------------------------------
SEEN = ('You are currently using your subscription to power your Claude Code usage\n\n'
        'Current session: 27% used \u00b7 resets Dec 11, 7:30pm (Europe/Stockholm)\n'
        'Current week (all models): 55% used \u00b7 resets Dec 17, 8am (Europe/Stockholm)\n'
        'Current week (Fable): 90% used \u00b7 resets Dec 17, 8am (Europe/Stockholm)\n\n'
        "What's contributing to your usage?\n  50%  Run fewer sessions at once\n")
at = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc)
rl = usage.parse(SEEN, at)
check('both windows are read, the week of all models (not of one model)',
      rl.get('five_hour', {}).get('used_percentage') == 27.0 and rl.get('seven_day', {}).get('used_percentage') == 55.0, rl)
check('the reset times are read in the time zone they name',
      datetime.fromisoformat(rl['five_hour']['resets_at']) == datetime(2026, 12, 11, 18, 30, tzinfo=timezone.utc)
      and datetime.fromisoformat(rl['seven_day']['resets_at']) == datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc), rl)
rl = usage.parse('Current session: 0% used\nCurrent week (all models): 3% used \u00b7 resets Jan 2, 6am (Europe/Stockholm)',
                 datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
check('no reset named: the percentage alone; a January reset seen in December is next year',
      rl['five_hour'] == {'used_percentage': 0.0, 'resets_at': None} and rl['seven_day']['resets_at'].startswith('2027-01-02'), rl)
rl = usage.parse('Current session: 5% used \u00b7 resets 1am (Europe/Stockholm)',
                 datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc))
check('a reset with no day is the next such time', rl['five_hour']['resets_at'].startswith('2026-12-12T01:00'), rl)
check('no percentage lines: no reading', usage.parse('Estimated cost: $0.0000', at) == {}, usage.parse('Total: 0', at))


# --- how claude is run -----------------------------------------------------------------------------------------
seen_run = {}


def fake_run(cmd, **kw):
    seen_run.update(cmd=cmd, **kw)
    return subprocess.CompletedProcess(cmd, 0, json.dumps({'result': SEEN, 'num_turns': 0}), '')


real_run, real_program = usage.subprocess.run, usage.onpath.program
usage.subprocess.run, usage.onpath.program = fake_run, lambda n: 'C:/bin/claude.exe'
os.environ.update(ANTHROPIC_API_KEY='k', CLAUDE_CODE_OAUTH_TOKEN='t', CLAUDECODE='1')
got = usage.ask('C:/slot')
usage.subprocess.run, usage.onpath.program = real_run, real_program
env = seen_run.get('env') or {}
check('ask: /usage in print mode, nothing saved, no customisations, on the slot folder, answer as given',
      got == SEEN and '/usage' in seen_run['cmd'] and '--no-session-persistence' in seen_run['cmd']
      and '--safe-mode' in seen_run['cmd'] and env.get('CLAUDE_CONFIG_DIR') == 'C:/slot', seen_run.get('cmd'))
check('ask: no key or token of this process goes along (it would answer for another account)',
      not [k for k in env if k.startswith('ANTHROPIC_') or k in ('CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDECODE')], list(env)[:5])


# --- a press ---------------------------------------------------------------------------------------------------
def folder(name, email, used=None, age_h=20):
    """A config folder; logged in when email is given, with an old reading when used is given."""
    f = tmp / name
    f.mkdir()
    if email:
        (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': email}}), encoding='utf-8')
    if used is not None:
        old = {k: {'used_percentage': used, 'resets_at': (NOW + timedelta(days=3)).timestamp()}
               for k in ('five_hour', 'seven_day')}
        (f / 'usage-latest.json').write_text(json.dumps({'at': (NOW - timedelta(hours=age_h)).isoformat(),
                                                         'rate_limits': old}), encoding='utf-8')
    return f


good = folder('a1', 'a@x', 10)
refused = folder('a2', 'b@x', 10)
out = folder('a3', None)
silent = folder('a4', 'd@x', 10)
p = refused / 'projects' / 'F--x' / 's.jsonl'
p.parent.mkdir(parents=True)
p.write_text(json.dumps({'type': 'assistant', 'timestamp': (NOW - timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S.000Z'),
                         'error': 'oauth_org_not_allowed', 'isApiErrorMessage': True, 'apiErrorStatus': 403,
                         'apiErrorCode': 'oauth_not_allowed_for_organization',
                         'message': {'model': '<synthetic>', 'content': []}}) + '\n', encoding='utf-8')
reg = tmp / 'accounts.json'
reg.write_text(json.dumps({'slots': [{'id': f'account{i}', 'label': f'Account {i}', 'folder': str(f), 'email': e}
                                     for i, f, e in ((1, good, 'a@x'), (2, refused, 'b@x'), (3, out, 'c@x'),
                                                     (4, silent, 'd@x'))]}), encoding='utf-8')
asked = []


def fake_ask(f):
    asked.append(Path(f).name)
    if Path(f).name == 'a4':
        raise subprocess.TimeoutExpired('claude', 60)
    if Path(f).name == 'a2':
        return 'You are currently using your subscription to power your Claude Code usage'
    return SEEN.replace('Dec 11, ', '').replace('Dec 17, ', '')


usage.ask = fake_ask
before = {s['id']: s for s in server.status(NOW, reg)['slots']}
check('before the press: the old numbers', before['account1']['five']['left'] == 90.0 and before['account1']['stale'],
      before['account1']['five'])

server.REGISTRY = reg
real_status = server.status
server.status = lambda now=None, registry=reg, everyday=tmp / 'none': real_status(now, registry, everyday)
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
req = urllib.request.Request(f'http://127.0.0.1:{srv.server_address[1]}/api/refresh-usage', data=b'{}',
                             headers={'Content-Type': 'application/json'})
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.loads(r.read())
except urllib.error.HTTPError as e:
    res = {'error': f'HTTP {e.code}'}
srv.shutdown()
failed = res.get('failed') or {}
after = {s['id']: s for s in server.status(NOW + timedelta(seconds=30), reg)['slots']}
a1 = after['account1']
check('POST /api/refresh-usage answers, and asks every logged-in account (not the logged-out one)',
      sorted(asked) == ['a1', 'a2', 'a4'], (res, asked))
check('the account shows the new percentages, seen now, not stale',
      a1['five']['left'] == 73.0 and a1['week']['left'] == 45.0 and not a1['stale']
      and datetime.fromisoformat(a1['seen']) >= NOW, a1)
check('the refused account stays refused, with no numbers and no error of its own',
      after['account2']['login_state'] == 'REFUSED' and after['account2']['five']['left'] is None
      and 'account2' not in failed, (after['account2']['login_state'], failed))
check('the logged-out account says so, as before the press',
      after['account3']['login_state'] == 'not logged in' and 'account3' not in failed, failed)
check('an account that gave nothing says why and keeps its old numbers',
      'no answer' in failed.get('account4', '') and after['account4']['five']['left'] == 90.0, failed)
check('the login files and usage-latest.json are as they were',
      json.loads((good / '.claude.json').read_text(encoding='utf-8'))['oauthAccount'] == {'emailAddress': 'a@x'}
      and json.loads((good / 'usage-latest.json').read_text(encoding='utf-8'))['rate_limits']['five_hour']['used_percentage'] == 10)

# a session on the account later writes newer numbers: those win over the fetched ones
newer = {k: {'used_percentage': 60, 'resets_at': (NOW + timedelta(days=3)).timestamp()} for k in ('five_hour', 'seven_day')}
(good / 'usage-latest.json').write_text(json.dumps({'at': (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat(),
                                                    'rate_limits': newer}), encoding='utf-8')
got = server.status(NOW + timedelta(seconds=30), reg)['slots'][0]['five']
check('a newer status-line reading wins over the fetched one', got['left'] == 40.0, got)

# only a hand edit makes these: an entry of the wrong shape counts as nothing, the account reading goes on
for bad in (5, 'str', [1], None, {'at': (NOW + timedelta(days=1)).isoformat(), 'rate_limits': 5}):
    usage.FETCHED.write_text(json.dumps({'a@x': bad}), encoding='utf-8')
    try:
        got = server.status(NOW + timedelta(seconds=30), reg)['slots'][0]['five']['left']
    except (AttributeError, TypeError) as e:
        got = repr(e)
    check(f'a cache entry {json.dumps(bad)[-20:]} counts as nothing', got == 40.0, got)

print('FAILED' if fails else 'all passed')
sys.exit(1 if fails else 0)
