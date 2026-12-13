"""Fresh usage on request (TASK-785): `claude -p /usage` per account slot, on that slot's own config folder.
It costs nothing (no model turn, checked 11 Dec 2026: num_turns 0, total_cost_usd 0, about 1 s): Claude Code asks
Anthropic with its own login, so the hub never reads a token. The readings go to the hub's own cache/usage-fetched.json
{login: {at, rate_limits}} (an account folder is never written by the hub); server.freshest_usage takes the newest of
that and the status line's usage-latest.json. Only a press asks: nothing polls.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import onpath

FETCHED = Path(__file__).resolve().parent / 'cache' / 'usage-fetched.json'
TIMEOUT_S = 60
# not handed on: this process's session markers, and any key or token (it would answer for another account)
DROP_ENV = ('CLAUDECODE', 'CLAUDE_CODE_', 'CLAUDE_PID', 'CLAUDE_EFFORT', 'AI_AGENT', 'CLAUDE_CONFIG_DIR', 'ANTHROPIC_')
LINE = re.compile(r'^Current (session|week \(all models\)): *([\d.]+)% used(?:.*?resets +(.+?))? *$', re.M)
RESET = re.compile(r'(?:([A-Z][a-z]{2}) (\d{1,2})(?:, (\d{4}))?(?:,| at) *)?(\d{1,2})(?::(\d\d))? *([ap]m)(?: *\(([^)]+)\))?')
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
_lock = threading.Lock()


def reset_time(text: str, now: datetime) -> str | None:
    """'Dec 11, 7:30pm (Europe/Stockholm)' or '6am (..)' as an ISO time; None when it is not understood."""
    m = RESET.search(text or '')
    if not m:
        return None
    month, day, year, hour, minute, half, zone = m.groups()
    try:
        tz = ZoneInfo(zone) if zone else now.astimezone().tzinfo
    except (KeyError, ValueError, OSError):
        tz = now.astimezone().tzinfo
    here = now.astimezone(tz)
    try:
        t = here.replace(hour=int(hour) % 12 + (12 if half == 'pm' else 0), minute=int(minute or 0), second=0, microsecond=0)
        if month:
            t = t.replace(year=int(year or here.year), month=MONTHS.index(month) + 1, day=int(day))
            if not year and t < here - timedelta(days=180):
                t = t.replace(year=t.year + 1)
        elif t < here:
            t += timedelta(days=1)
    except ValueError:
        return None
    return t.isoformat()


def parse(text: str, now: datetime) -> dict:
    """The words of /usage as the status line's rate_limits shape; {} when no window is in them."""
    out = {}
    for which, used, reset in LINE.findall(text or ''):
        out['five_hour' if which == 'session' else 'seven_day'] = {'used_percentage': float(used),
                                                                   'resets_at': reset_time(reset, now)}
    return out


def ask(folder) -> str:
    """What `claude -p /usage` answers on this config folder. No session is saved; hooks, plug-ins and MCP are off."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(DROP_ENV)}
    env['CLAUDE_CONFIG_DIR'] = str(folder)
    with tempfile.TemporaryDirectory(prefix='hub-usage-', ignore_cleanup_errors=True) as empty:
        r = subprocess.run([onpath.program('claude'), '-p', '/usage', '--output-format', 'json',
                            '--no-session-persistence', '--safe-mode'],
                           cwd=empty, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=TIMEOUT_S,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if r.returncode:
        raise OSError(f'claude ended with {r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}')
    return str(json.loads(r.stdout).get('result') or '')


def fetched() -> dict:
    """{login (lower case): {at, rate_limits}} of the presses so far. An entry of another shape (a hand edit) is
    left out."""
    try:
        d = json.loads(FETCHED.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict) and isinstance(v.get('rate_limits'), dict)}


def one(folder):
    """(rate_limits, at, why): why = the reason there are no numbers."""
    try:
        text = ask(folder)
    except subprocess.TimeoutExpired:
        return {}, None, f'no answer in {TIMEOUT_S} s'
    except (OSError, ValueError, AttributeError) as e:
        return {}, None, str(e)
    now = datetime.now(timezone.utc)
    rl = parse(text, now)
    return rl, now.isoformat(), None if rl else 'Claude Code gave no usage numbers'


def refresh(logins: dict) -> dict:
    """Ask every account at once: logins = {slot id: (folder, login)}. Saves what came and answers {slot id: why} for
    those that gave nothing."""
    if not logins:
        return {}
    with ThreadPoolExecutor(max_workers=len(logins)) as ex:
        got = dict(zip(logins, ex.map(one, (folder for folder, _ in logins.values()))))
    with _lock:
        kept = fetched()
        for slot, (rl, at, _) in got.items():
            if rl:
                kept[logins[slot][1].lower()] = {'at': at, 'rate_limits': rl}
        FETCHED.parent.mkdir(parents=True, exist_ok=True)
        new = FETCHED.with_suffix('.tmp')
        new.write_text(json.dumps(kept), encoding='utf-8')
        os.replace(new, FETCHED)
    return {slot: why for slot, (_, _, why) in got.items() if why}
