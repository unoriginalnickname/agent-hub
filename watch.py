"""Stuck work (4 Dec 2026): what an agent or driver left hanging, for Needs you.

  over_time    a start-agent / driver run whose process still lives past its own max_minutes
  died         a run still marked running whose process is gone (it ended without its report), started in the last
               two days (older ones are history, not news)
  quiet        a running driver (its lock is held) whose driver.log, busy.txt and state.json have not changed for
               QUIET_MIN minutes
  stale_claim  a card claim (out/claims/task-N.json) whose claude process is gone

Process checks compare the start time too (Windows reuses pids). Read only: nothing here stops or clears anything.
  py -3 watch.py         print what is stuck now
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

FALLOUT = Path(os.environ.get('HUB_FALLOUT', 'F:/development/fallout'))
QUIET_MIN = 90          # a driver job may build for an hour (build_minutes 60) without writing a line
DIED_WINDOW_H = 48
PID_SLACK_S = 15


def proc_started(pid) -> float | None:
    """The process's start time (epoch s), or None when there is no such process."""
    try:
        import psutil
        return psutil.Process(int(pid)).create_time()
    except Exception:  # noqa: BLE001 - no psutil, no access, no process: unknown counts as gone only with psutil
        return None


def alive(pid, started: float | None) -> bool | None:
    """True/False, or None when it cannot be told (no psutil)."""
    try:
        import psutil  # noqa: F401
    except ImportError:
        return None
    if not pid:
        return False
    t = proc_started(pid)
    if t is None:
        return False
    return started is None or abs(t - started) < PID_SLACK_S


def epoch(text) -> float | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


def card_of(name: str) -> int | None:
    import re
    m = re.search(r'(?:task|driver|loop|plan-round|minimal-driver-review)-(\d+)', name)
    return int(m.group(1)) if m else None


def delivered(root: Path, st: dict) -> bool:
    """The run wrote the report it was asked for (its state was only never closed: nothing is lost)."""
    exp = st.get('expect')
    if not exp:
        return False
    p = Path(exp)
    p = p if p.is_absolute() else root / p
    try:
        return p.stat().st_size >= int(st.get('min_bytes') or 1)
    except (OSError, ValueError):
        return False


def agent_runs(root: Path, now: float) -> list[dict]:
    out = []
    agents = root / 'out' / 'agents'
    if not agents.is_dir():
        return out
    for d in agents.iterdir():
        f = d / 'state.json'
        if not f.is_file():
            continue
        try:
            st = json.loads(f.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or st.get('status') != 'running' or not st.get('runs'):
            continue
        r = st['runs'][-1]
        if not isinstance(r, dict) or r.get('end'):
            continue
        start = epoch(r.get('start'))
        if start is None:
            continue
        live = alive(r.get('pid'), epoch(r.get('pid_start')) or start)
        mins = (now - start) / 60
        name, card = st.get('name') or d.name, card_of(st.get('name') or d.name)
        if live and r.get('max_minutes') and mins > float(r['max_minutes']):
            out.append({'kind': 'over_time', 'name': name, 'card': card, 'minutes': round(mins),
                        'text': f"{name} has run {round(mins)} min, over its {round(float(r['max_minutes']))} min limit",
                        'pid': r.get('pid')})
        elif live is False and now - start < DIED_WINDOW_H * 3600 and not delivered(root, st):
            out.append({'kind': 'died', 'name': name, 'card': card, 'at': r.get('start'),
                        'text': f"{name} stopped without its report (started {r.get('start', '')[5:16].replace('T', ' ')})"})
    return out


def quiet_drivers(root: Path, now: float) -> list[dict]:
    import drivers
    out = []
    base = root / 'out'
    if not base.is_dir():
        return out
    for lock in base.glob('*/driver/driver.lock'):
        home = lock.parent
        if not drivers.held(lock):
            continue
        last = max((p.stat().st_mtime for p in (home / 'driver.log', home / 'busy.txt', home / 'state.json') if p.is_file()),
                   default=None)
        if last is None:
            continue
        mins = (now - last) / 60
        if mins > QUIET_MIN:
            card = int(home.parent.name) if home.parent.name.isdigit() else None
            out.append({'kind': 'quiet', 'card': card, 'minutes': round(mins),
                        'text': f"driver TASK-{card} runs but has written nothing for {round(mins)} min"})
    return out


def stale_claims(root: Path) -> list[dict]:
    out = []
    claims = root / 'out' / 'claims'
    if not claims.is_dir():
        return out
    for f in claims.glob('task-*.json'):
        try:
            c = json.loads(f.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(c, dict):
            continue
        live = alive(c.get('claude_pid'), c.get('claude_started'))
        if live is False:
            out.append({'kind': 'stale_claim', 'card': c.get('task'), 'file': str(f),
                        'text': f"TASK-{c.get('task')} is claimed by a session that is gone (since {c.get('last_seen_text', '?')})"})
    return out


def stuck(root: Path | None = None, now: float | None = None) -> list[dict]:
    root = root or FALLOUT
    now = now or time.time()
    found = []
    for fn in (lambda: agent_runs(root, now), lambda: quiet_drivers(root, now), lambda: stale_claims(root)):
        try:
            found += fn()
        except Exception:  # noqa: BLE001 - one source failing must not hide the others
            continue
    return found


if __name__ == '__main__':
    for s in stuck():
        print(f"{s['kind']:12} {s['text']}")
    sys.exit(0)
