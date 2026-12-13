"""drivers.py: the Fallout card drivers as seen from the hub (GET /api/drivers, POST /api/driver, Needs you).

A driver is `py -3 F:/development/fallout/tools/driver.py -Card <n>`; its state is F:/development/fallout/out/<n>/driver/
(state.json, PAUSE, FINISH, OWNER.md, driver.log, account.txt, driver.lock). This module reads those files and, for the
buttons, runs driver.py itself (the driver stays the one writer of its state):
  start   driver.py -Card n -Account k     k from the slot's driver_flag in accounts.json, never the everyday ~/.claude
  pause   driver.py -Card n -Pause -Why '...'      go   -Go      finish   -Finish
  drop    driver.py -Card n -Resolve <job> -Why '...'   a parked job the owner drops (applies at the next tick)
  yes     an 'OWNER-YES FULL-LIVE: <date> <owner words>' line appended to the job file (driver.py's own rule, TASK-638)
Land and rewrite of a parked job need a new job file written by an agent: not a button here yet.

Running = another process holds the byte lock on driver.lock (driver.py's own one-driver-per-card lock).
Open owner lines: the same rule as driver.open_owner_lines (after the newest (answered) line, no (info), no "no
decision" lines, none a later event settled); keep the two in step.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

FALLOUT = Path(os.environ.get('HUB_FALLOUT') or 'F:/development/fallout')
EVERYDAY = Path.home() / '.claude'
PY = [sys.executable]
ACT_TIMEOUT_S = 60
SESSION_ENV = ('CLAUDECODE', 'CLAUDE_CODE_', 'CLAUDE_PID', 'CLAUDE_EFFORT', 'AI_AGENT', 'CLAUDE_CONFIG_DIR')

# the OWNER.md line markers, as in driver.py
INFO, ANSWERED, DECIDE = '(info) ', '(answered) ', '(decide) '
SUITE_RED = 'full mock suite RED on '
MAIN_CLASH = 'could not be merged into '
FULL_LIVE = 'asks for the full live suite'
NO_ASK = re.compile(r'(none|nothing( new)?|no( new)?( owner)? decisions?( needed)?)\.?', re.I)
JOB = re.compile(r'\b(job-[\w-]+)')


class DriverError(ValueError):
    """A request the hub refuses (unknown card, op or account)."""


def out_dir(root: Path | None = None) -> Path:
    return (root or FALLOUT) / 'out'


def read(p: Path) -> str:
    try:
        return p.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return ''


def held(lock: Path) -> bool:
    """True when a driver holds its lock (byte 0 of driver.lock, msvcrt). Taken and given back at once when free."""
    if not lock.is_file():
        return False
    try:
        import msvcrt
    except ImportError:
        return False
    try:
        f = open(lock, 'a+b')
    except OSError:
        return False
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return True
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    f.close()
    return False


def settled(line: str, state: dict) -> bool:
    stamp = line[2:21]
    if SUITE_RED in line and stamp < state.get('suite_green_at', ''):
        return True
    if MAIN_CLASH in line and stamp < state.get('main_clear_at', ''):
        return True
    return DECIDE in line and any(j.get('status') == 'resolved' and re.search(rf'(?<![\w-]){re.escape(j["id"])}(?![\w-])', line)
                                  for j in (state.get('jobs') or {}).values())


def open_lines(text: str, state: dict) -> list[str]:
    lines = [l for l in text.strip().splitlines() if l.startswith('- ')]
    last = max((i for i, l in enumerate(lines) if ANSWERED in l), default=-1)
    out = [l for l in lines[last + 1:] if INFO not in l
           and not NO_ASK.fullmatch(re.sub(r'^- [\d-]+ [\d:]+ ', '', l).strip())]
    return [l for l in out if not settled(l, state)]


def decision(line: str, card: str, jobs: dict) -> dict:
    """One open OWNER.md line -> {kind, at, text, job, actions}. kind: full_live (yes / drop), parked (land / rewrite /
    drop), suite_red, main_clash, question. actions are what the hub can do itself (land/rewrite are listed, not run)."""
    m = re.match(r'^- ([\d-]+ [\d:]+) ?(.*)$', line)
    at, text = (m.group(1), m.group(2)) if m else (None, line[2:])
    text = text.replace(DECIDE, '', 1).strip()
    text = re.sub(r'\bjob (job-)', r'\1', text)   # the driver writes 'job job-178-...': say the name once
    job = next((j for j in JOB.findall(text) if j in jobs), None)
    if FULL_LIVE in text:
        kind, actions = 'full_live', ['yes', 'drop']
    elif DECIDE in line:
        kind, actions = 'parked', ['land', 'rewrite', 'drop']
    elif SUITE_RED in text:
        kind, actions = 'suite_red', []
    elif MAIN_CLASH in text:
        kind, actions = 'main_clash', []
    else:
        kind, actions = 'question', []
    return {'card': card, 'kind': kind, 'at': at, 'text': text, 'job': job, 'actions': actions}


def slot_of(folder: str, slots: list) -> dict | None:
    n = os.path.normcase(os.path.abspath(folder)) if folder else None
    return next((s for s in slots if n and os.path.normcase(os.path.abspath(s.get('folder') or '')) == n), None)


def pause_of(text: str) -> dict | None:
    """PAUSE: '<when> paused by: <who>; why: <why>' (driver.pause_note); an older free-form file is kept whole."""
    if not text.strip():
        return {'at': None, 'by': None, 'why': None}
    m = re.match(r'^(\S+ \S+) paused by: (.*?); why: (.*)$', text.strip(), re.S)
    return {'at': m.group(1), 'by': m.group(2), 'why': m.group(3)} if m else {'at': None, 'by': None, 'why': text.strip()}


def last_line(log: Path) -> dict | None:
    try:
        size = log.stat().st_size
        with open(log, 'rb') as f:
            f.seek(max(0, size - 8000))
            tail = f.read().decode('utf-8', 'replace').strip().splitlines()
        return {'text': tail[-1][:300] if tail else '', 'modified': time.strftime('%Y-%m-%d %H:%M:%S',
                                                                                  time.localtime(log.stat().st_mtime))}
    except OSError:
        return None


def one(home: Path, slots: list, card_status: dict) -> dict:
    """One driver: jobs done/total, state (running / paused / finishing / idle / done), PAUSE reason, account, decisions."""
    card = home.parent.name
    st = {}
    try:
        st = json.loads(read(home / 'state.json') or '{}')
    except ValueError:
        pass
    jobs = st.get('jobs') or {}
    by = {}
    for j in jobs.values():
        by[j.get('status', '?')] = by.get(j.get('status', '?'), 0) + 1
    running, paused, finishing = held(home / 'driver.lock'), (home / 'PAUSE').is_file(), (home / 'FINISH').is_file()
    cs = card_status.get(card)
    if paused:
        state = 'paused'
    elif running:
        state = 'finishing' if finishing else 'running'
    elif cs in ('Done', 'Awaiting Review') or (jobs and all(j.get('status') in ('done', 'resolved', 'planned')
                                                               for j in jobs.values()) and cs != 'In Progress'):
        state = 'done'
    else:
        state = 'idle'
    acc = read(home / 'account.txt').strip()
    every = bool(acc) and os.path.normcase(os.path.abspath(acc)) == os.path.normcase(os.path.abspath(EVERYDAY))
    slot = None if every else slot_of(acc, slots)   # the everyday login is named as such, even if a slot points at it
    decisions = [decision(l, card, jobs) for l in open_lines(read(home / 'OWNER.md'), st)]
    parked = [j['id'] for j in jobs.values() if j.get('status') == 'parked' and j.get('triage') == 'owner']
    return {'card': card, 'card_status': cs, 'state': state, 'running': running, 'paused': paused, 'finishing': finishing,
            'pause': pause_of(read(home / 'PAUSE')) if paused else None,
            'jobs': {'done': by.get('done', 0), 'total': len(jobs), 'by_status': by},
            'planner': st.get('planner') or None,
            'account': {'folder': acc or None, 'slot': slot['id'] if slot else None,
                        'label': (slot.get('label') or slot['id']) if slot else ('everyday login' if every else None),
                        'everyday': every},
            'decisions': decisions, 'parked_for_owner': parked, 'last_log': last_line(home / 'driver.log')}


ORDER = {'running': 0, 'finishing': 1, 'paused': 2, 'idle': 3, 'done': 4}


def drivers(slots: list, card_status: dict | None = None, root: Path | None = None) -> dict:
    """Every out/<card>/driver folder that has a state.json; running first, then paused, idle, done; newest card first."""
    homes = [p.parent for p in out_dir(root).glob('*/driver/state.json') if p.parent.parent.name.isdigit()]
    found = [one(h, slots, card_status or {}) for h in homes]
    found.sort(key=lambda d: (ORDER[d['state']], -int(d['card'])))
    return {'drivers': found, 'decisions': [x for d in found for x in d['decisions']]}


# ------------------------------------------------------------------------------------------------------------ actions
def clean_env() -> dict:
    """This process's environment without Claude session markers and without CLAUDE_CONFIG_DIR (driver.py sets that
    from -Account; a hub started in a Claude session must not hand on its own login)."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(SESSION_ENV)}


def account_flag(slot: dict) -> list[str]:
    """The slot's driver flag ('-Account 1') as argv; DriverError when it has none, is not logged in right, or is the
    everyday folder (five old drivers ran there, 3 Dec 2026)."""
    folder = os.path.normcase(os.path.abspath(slot.get('folder') or ''))
    every = os.path.normcase(os.path.abspath(EVERYDAY))
    if not slot.get('folder') or folder == every or folder.startswith(every + os.sep):
        raise DriverError(f"{slot.get('id')}: no own folder; a driver never runs on the everyday login")
    if slot.get('login_state') != 'ok':
        raise DriverError(f"{slot.get('label') or slot.get('id')} cannot start a driver: {slot.get('login_state')}")
    flag = str(slot.get('driver_flag') or '').split()
    if len(flag) != 2 or flag[0] != '-Account' or not flag[1].isdigit():
        raise DriverError(f"{slot.get('id')}: accounts.json gives no driver_flag '-Account <n>'")
    # driver.py turns -Account n into ~/.claude-account<n>: it must be this slot's folder, or the flag lies
    want = os.path.normcase(os.path.abspath(Path.home() / f'.claude-account{flag[1]}'))
    if want != folder:
        raise DriverError(f"{slot.get('id')}: driver_flag {' '.join(flag)} means {want}, but the slot folder is {folder}")
    return flag


def command(req: dict, status: dict, root: Path | None = None) -> tuple[list[str], str | None]:
    """{card, op, why?, account?, job?} -> (driver.py argv, the account id used). DriverError for anything unclear."""
    card = str(req.get('card') or '')
    if not card.isdigit():
        raise DriverError('card must be a card number')
    op = req.get('op')
    why = ' '.join(str(req.get('why') or '').split())
    script = str((root or FALLOUT) / 'tools' / 'driver.py')
    base = [*PY, script, '-Card', card]
    if op == 'start':
        from server import recommend
        slots = status.get('slots', [])
        aid = req.get('account') or (recommend(slots) or {}).get('id')
        slot = next((s for s in slots if s['id'] == aid), None)
        if slot is None:
            raise DriverError(f'no account {aid!r}' if aid else 'no account can start a driver now')
        return base + account_flag(slot), slot['id']
    if op == 'pause':
        if not why:
            raise DriverError('pause needs a reason (why)')
        return base + ['-Pause', '-Why', why], None
    if op in ('go', 'finish'):
        return base + ['-' + op.capitalize()], None
    if op == 'drop':
        job = str(req.get('job') or '')
        if not re.fullmatch(r'job-[\w-]+', job):
            raise DriverError('drop needs the job id')
        return base + ['-Resolve', job, '-Why', why or 'owner: drop (from the hub)'], None
    raise DriverError(f'unknown op {op!r}')


def approve_full_live(card: str, job: str, words: str, root: Path | None = None) -> str:
    """Yes to a job's full live run: the line driver.py waits for, appended to the job file. Returns the file."""
    if not card.isdigit() or not re.fullmatch(r'job-[\w-]+', job or ''):
        raise DriverError('yes needs a card and a job id')
    words = ' '.join(words.split())
    if not words:
        raise DriverError('yes needs the owner words (why it may run the full live suite)')
    f = out_dir(root) / card / 'driver' / 'jobs' / f'{job}.md'
    if not f.is_file():
        raise DriverError(f'no job file {f}')
    with open(f, 'a', encoding='utf-8') as fh:
        fh.write(f"\n\nOWNER-YES FULL-LIVE: {time.strftime('%Y-%m-%d')} {words}\n")
    return str(f)


def act(req: dict, status: dict, run=subprocess.run, root: Path | None = None) -> dict:
    """Run one button. {ok, op, card, output, account?}; DriverError when refused or driver.py says no."""
    if req.get('op') == 'yes':
        f = approve_full_live(str(req.get('card') or ''), str(req.get('job') or ''), str(req.get('why') or ''), root)
        return {'ok': True, 'op': 'yes', 'card': str(req['card']), 'output': f'OWNER-YES line added to {f}'}
    argv, account = command(req, status, root)
    try:
        r = run(argv, cwd=str(root or FALLOUT), env=clean_env(), capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=ACT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise DriverError(f'driver.py did not answer in {ACT_TIMEOUT_S} s')
    except OSError as e:
        raise DriverError(f'driver.py did not start: {e}')
    out = ((r.stdout or '') + (r.stderr or '')).strip()
    if r.returncode != 0:
        raise DriverError(out or f'driver.py exit {r.returncode}')
    return {'ok': True, 'op': req.get('op'), 'card': str(req.get('card')), 'output': out, 'account': account}
