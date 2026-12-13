"""Tests for watch.py (stuck work for Needs you) on a fake Fallout folder: this test's own process is the "live" agent,
a finished child process the "gone" one. Nothing real is read.
  py -3 F:/development/hub/tests/test_watch.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import psutil  # noqa: E402
import watch  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


ME = os.getpid()
ME_START = datetime.fromtimestamp(psutil.Process(ME).create_time()).isoformat()
gone = subprocess.Popen([sys.executable, '-c', 'pass'])
gone.wait()
GONE = gone.pid
iso = lambda dt: dt.strftime('%Y-%m-%dT%H:%M:%S')  # noqa: E731
NOW = datetime.now()


def agent(root, name, pid, pid_start, start, max_minutes=30, status='running', expect=None, end=None):
    d = root / 'out' / 'agents' / name
    d.mkdir(parents=True)
    (d / 'state.json').write_text(json.dumps({
        'name': name, 'status': status, 'expect': expect, 'min_bytes': 10,
        'runs': [{'start': iso(start), 'end': end, 'pid': pid, 'pid_start': pid_start, 'max_minutes': max_minutes}]}),
        encoding='utf-8')


with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    agent(root, 'task-700-a1', ME, ME_START, NOW - timedelta(minutes=50))                    # live, over 30 min
    agent(root, 'task-701-a1', ME, ME_START, NOW - timedelta(minutes=5))                     # live, in time
    agent(root, 'task-702-a1', GONE, iso(NOW), NOW - timedelta(hours=2))                     # gone, recent
    agent(root, 'task-703-a1', GONE, iso(NOW), NOW - timedelta(days=5))                      # gone, old: history
    agent(root, 'task-704-a1', GONE, iso(NOW), NOW - timedelta(hours=1), expect='out/704/report.md')   # gone, delivered
    (root / 'out' / '704').mkdir(parents=True)
    (root / 'out' / '704' / 'report.md').write_text('x' * 50, encoding='utf-8')
    agent(root, 'task-705-a1', ME, iso(NOW - timedelta(days=3)), NOW - timedelta(minutes=50))   # pid reused by another process
    agent(root, 'task-706-a1', GONE, iso(NOW), NOW - timedelta(hours=1), status='finished', end=iso(NOW))   # closed

    # drivers: 800 runs (lock held here) and is quiet; 801 runs and just wrote; 802 is quiet but not running
    import msvcrt
    held = []
    for card, age_min, lock in ((800, 200, True), (801, 1, True), (802, 200, False)):
        home = root / 'out' / str(card) / 'driver'
        home.mkdir(parents=True)
        for f in ('driver.log', 'state.json'):
            (home / f).write_text('x', encoding='utf-8')
            old = time.time() - age_min * 60
            os.utime(home / f, (old, old))
        (home / 'driver.lock').write_bytes(b'\0')
        if lock:
            fh = open(home / 'driver.lock', 'r+b')
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            held.append(fh)

    claims = root / 'out' / 'claims'
    claims.mkdir(parents=True)
    (claims / 'task-900.json').write_text(json.dumps({'task': 900, 'claude_pid': GONE, 'claude_started': time.time(),
                                                      'last_seen_text': '2026-11-20 15:52:51'}), encoding='utf-8')
    (claims / 'task-901.json').write_text(json.dumps({'task': 901, 'claude_pid': ME,
                                                      'claude_started': psutil.Process(ME).create_time()}), encoding='utf-8')

    found = watch.stuck(root)
    by = {(s['kind'], s.get('card')) for s in found}
    check('a live run past its max_minutes is over time', ('over_time', 700) in by, by)
    check('a live run in time is not listed', not any(c == 701 for _, c in by), by)
    check('a recent run whose process is gone is listed as died', ('died', 702) in by, by)
    check('a gone run from days ago is history, not news', not any(c == 703 for _, c in by), by)
    check('a gone run that wrote its report is not listed', not any(c == 704 for _, c in by), by)
    check('a reused pid (another start time) is not the run: it counts as gone, not over time',
          ('over_time', 705) not in by, by)
    check('a closed run is never listed', not any(c == 706 for _, c in by), by)
    check('a running driver silent for 200 min is quiet', ('quiet', 800) in by, by)
    check('a running driver that just wrote is not', not any(c == 801 for _, c in by), by)
    check('a quiet driver that is not running is not', not any(c == 802 for _, c in by), by)
    check('a claim by a gone session is stale', ('stale_claim', 900) in by, by)
    check('a claim by a live session is kept', ('stale_claim', 901) not in by, by)
    check('every item has a text', all(s.get('text') for s in found), found)
    for fh in held:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        fh.close()

check('a missing Fallout folder is nothing stuck, not an error', watch.stuck(Path(tempfile.gettempdir()) / 'no-such-fallout') == [])
print(f'hub watch tests: {fails} failed')
sys.exit(1 if fails else 0)
