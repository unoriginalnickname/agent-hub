"""server.py: the main hub (TASK-653, owner 2 Dec 2026: "a main hub ... where the accounts can't be changed").

  py -3 F:/development/hub/server.py            serve the hub on http://127.0.0.1:8765 and open it in the browser
  py -3 F:/development/hub/server.py -NoOpen    serve only
  py -3 F:/development/hub/server.py -Json      print the accounts as JSON once and exit
  py -3 F:/development/hub/server.py -NoOpen -Port 8790 -Plugins <dir>   another port / another plug-in folder

PLUG-INS (TASK-656): a tool that has its own local page plugs into the hub with ONE file, plugins/<id>.json next to
this file. The hub shows each file as its own tab, live (the tool's page in a frame); the tool knows nothing of the
hub, and adding or removing a file needs no hub code change (the folder is read on every GET /api/plugins).
  name         the tab label                                                   (required)
  page         the page to show; must be http://127.0.0.1 or http://localhost   (required)
  start        the command that starts the tool, shown when it is not running  (required; the hub never runs it)
  state        optional JSON file the tool writes (e.g. its port and token); its top-level fields fill {field}
               placeholders in page and alive. Missing file = not running.
  alive        optional URL; the tool is running when it answers 200 within 1 s (default: page)
  alive_match  optional {field: value} the alive answer's JSON must contain (tells our tool from another on the port)
  order        optional number, tabs sort by it, then by name
  place        optional "agents": shown as the Agents tab's workspace (beside Start agent and Drivers), not as a tab
  uses         optional list of what the hub sends the page: accounts, theme, shown, tablist, select, close, view, add, rename, parent
  gives        optional list of what the page may ask the hub: sheet, tab, needs, open, tabs
               (the connector the page loads from the hub, app/public/connector.js, says how; unknown names dropped)
A tool that is not running shows "not running" and its start command, never a blank frame. The filled page address
(it may carry a token) is handed only to this hub's own page: /api/plugins answers only to Host 127.0.0.1/localhost
on the hub's port, and only with the address of a tool that is on 127.0.0.1.

START AGENT (TASK-655): GET /api/launch lists the profiles (profiles.json), accounts and defaults; POST /api/launch
{folder, profile, account} opens Claude Code as a tab in "Agent terminals" (launch.py; same Host check as plug-ins).
Only a slot whose login is ok starts (WRONG LOGIN / not logged in are refused, also when picked by hand). POST
/api/login {account} opens a tab on that slot's own folder (CLAUDE_CONFIG_DIR, that tab only) where the owner types
/login as the registry email; the hub never logs in or out itself. No hub session ever gets the everyday ~/.claude.

REDESIGN (3 Dec 2026, branch hub-redesign): GET /api/state = the page's picture as JSON for any session (recommended
account, Needs you, accounts, drivers, backlog tiles, to-do Now); GET /api/backlog (backlog.py, reads the Fallout cards:
the Backlog tab's stats); GET /api/board (board.py: the `backlog browser` board that tab frames, kept running);
GET /api/drivers and POST /api/driver {card, op: start|pause|go|finish|drop|yes} (drivers.py, runs driver.py).
recommend() is the one rule for "the recommended account" (Start agent and Start driver use it too).
Sessions (sessions.py): POST /api/launch also takes {card, kind: work|review|continue, handoff, message}; GET
/api/launch?card=N&kind=work drafts the sheet; GET /api/sessions (who is on which card, from launch.log + live tabs);
GET /api/handoffs[?card=N], POST /api/handoff {text, card?, account?}. Open handoffs show in Needs you.

REFRESH (TASK-785): POST /api/refresh-usage (the accounts panel's button) asks each logged-in account for its usage
now with `claude -p /usage` (usage.py: free, about a second, nothing polls).

Reads the accounts only; it writes TODO.md (POST /api/todo: add, tick, move) and, per launch, launch.log. The fixed account slots are in accounts.json next to this file: each slot is its own Claude config folder,
logged in once and never switched (the everyday ~/.claude is in no slot, so a log-in there changes nothing here).
Per slot: the login found in <folder>/.claude.json against the registry's (WRONG LOGIN when they differ), the usage its
status line last wrote to <folder>/usage-latest.json (or, newer, to an also_read folder with the same login), and
the plan end the owner gave. One server per port: a second start only opens the page.
An account Claude Code refuses ("can't use your Claude subscription", TASK-725) is login_state REFUSED: no numbers,
never recommended or started on, until a session on it answers again (the rule: refused() of the Fallout
tools/accounts.py, loaded by path; env HUB_ACCOUNTS).
The page is the React + three.js app in app/, a git submodule of agent-control-panel (built into app/dist by
tests/run.py: npm run build:live with VITE_TITLE=Hub).
Advice per slot (plan_advice): usable = min(5h, week) and grey when 0; whether a week reset comes before the plan ends;
"do not renew" when the week is dry past the plan end; the rotation pool (active/cooling/ending/lapsed/fresh, the next
clean account to switch on, which to swap out); a burn flag names that clean account. The hub only advises.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import usage as usage_ask

HERE = Path(__file__).resolve().parent
REGISTRY = HERE / 'accounts.json'
DIST = HERE / 'app' / 'dist'
EVERYDAY = Path.home() / '.claude'   # the owner's everyday login: in no slot; read only (whose planet its tabs get)
TODO = HERE / 'TODO.md'
TODO_PARTS = ('Now', 'Soon', 'Someday', 'Done')
PLUGINS = HERE / 'plugins'
LOOPBACK = ('127.0.0.1', 'localhost')
ALIVE_S = 1.0
PORT = 8765
STALE_HOURS = 6          # numbers older than this are marked stale
BURN_PLAN_DAYS = 7       # plan ends within this many days ...
BURN_WEEK_HOURS = 24     # ... or the week resets within this many hours
BURN_MIN_LEFT = 25       # ... with at least this much of the week left: use it
ACCOUNTS_PY = Path(os.environ.get('HUB_ACCOUNTS') or 'F:/development/fallout/tools/accounts.py')
_accounts = {}           # (path, mtime) -> the loaded accounts.py (it keeps its own log cache)


def when(v):
    """A reset or seen time as an aware datetime (epoch s/ms or ISO), or None."""
    if v in (None, ''):
        return None
    # A bad value is no time, never a crash: one odd usage file could take down /api/state (3 Dec 2026 audit).
    try:
        n = float(v)
        return datetime.fromtimestamp(n / 1000 if n > 1e12 else n, timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        try:
            t = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
        except ValueError:
            return None
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)   # no zone given: read as UTC, so it compares


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None


def login_of(folder: Path):
    d = read_json(folder / '.claude.json') or {}
    login = (d.get('oauthAccount') or {}).get('emailAddress')
    if not login and folder.name == '.claude':  # the everyday folder: Claude Code keeps its login in ~/.claude.json
        login = ((read_json(folder.parent / '.claude.json') or {}).get('oauthAccount') or {}).get('emailAddress')
    return login


def window(lim, now):
    """One usage window: percent left, reset time, whether the reset has passed (then it is full again)."""
    if not isinstance(lim, dict):
        return {'left': None, 'resets_at': None, 'reset_passed': False}
    reset = when(lim.get('resets_at'))
    if reset and reset <= now:
        return {'left': 100.0, 'resets_at': reset.isoformat(), 'reset_passed': True}
    try:
        used = float(lim['used_percentage']) if lim.get('used_percentage') is not None else None
    except (TypeError, ValueError):
        used = None
    return {'left': None if used is None else round(100.0 - used, 1),
            'resets_at': reset.isoformat() if reset else None, 'reset_passed': False}


def reading(folder: Path) -> dict:
    """The folder's usage-latest.json, or {} when it holds no usage window: an empty rate_limits is no reading and
    must neither look fresh nor hide an older real one (owner 3 Dec 2026)."""
    u = read_json(folder / 'usage-latest.json') or {}
    rl = u.get('rate_limits') if isinstance(u, dict) else None
    return u if isinstance(rl, dict) and any(isinstance(rl.get(k), dict) for k in ('five_hour', 'seven_day')) else {}


def freshest_usage(slot_folder: Path, email: str | None, also: list) -> tuple[dict, str]:
    """Usage belongs to the login, not the folder: the newest usage-latest.json among the slot folder and every other
    folder (also_read and the other slots) that is logged in as the slot's email (owner 3 Dec 2026: account 3 stood
    still, its sessions run in ~/.claude). A slot folder logged in as another account gives its numbers to that account,
    never to its own slot: otherwise the slot shows someone else's usage and the real account looks unused (clean).
    What the refresh button fetched for the login (usage.py) counts like another such file."""
    if not email:
        return reading(slot_folder), str(slot_folder)
    best, src = {}, str(slot_folder)
    for f in (slot_folder, *map(Path, also)):
        if (login_of(f) or '').lower() != email.lower():
            continue
        u = reading(f)
        a, b = when(u.get('at')), when(best.get('at'))
        if (u and not best) or (a and (b is None or a > b)):
            best, src = u, str(f)
    u = usage_ask.fetched().get(email.lower()) or {}
    a, b = when(u.get('at')), when(best.get('at'))
    if a and (b is None or a > b):
        best, src = u, str(usage_ask.FETCHED)
    return best, src


def refused_at(folder: Path, also: list):
    """When Claude Code last refused the account of folder, while that is the newest news from its login (TASK-725),
    else None. Never raises: without that rule (no accounts.py, an older one) no account is called refused."""
    try:
        key = (str(ACCOUNTS_PY), ACCOUNTS_PY.stat().st_mtime)
        mod = _accounts.get(key)
        if mod is None:
            spec = importlib.util.spec_from_file_location('accounts_hub', ACCOUNTS_PY)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _accounts[key] = mod
        return mod.refused(folder, also)
    except Exception:  # noqa: BLE001 - the page and every start must keep working
        return None


def slot_status(slot: dict, now: datetime, also: list = ()) -> dict:
    folder = Path(slot['folder'])
    out = {k: slot.get(k) for k in ('id', 'label', 'tag', 'colour', 'folder', 'email', 'plan_ends', 'driver_flag')}
    alarms, burn = [], []
    if not folder.is_dir():
        out.update(login=None, login_state='no folder', seen=None, stale=True,
                   five=window(None, now), week=window(None, now), plan_days_left=None)
        alarms.append(f'folder {folder} does not exist')
        out.update(alarms=alarms, burn=burn)
        return out
    login = login_of(folder)
    if not login:
        state = 'not logged in'
        alarms.append('not logged in: log in once in this folder')
    elif not slot.get('email'):
        state = 'unregistered'
        alarms.append(f'logged in as {login}, but the registry names no login: put it in accounts.json')
    elif login.lower() != slot['email'].lower():
        state = 'WRONG LOGIN'
        alarms.append(f'WRONG LOGIN: {login}, the registry says {slot["email"]}')
    else:
        state = 'ok'
    usage, usage_from = freshest_usage(folder, slot.get('email'), also)
    rl = usage.get('rate_limits') or {}
    seen = when(usage.get('at'))
    five, week = window(rl.get('five_hour'), now), window(rl.get('seven_day'), now)
    stale = seen is None or now - seen > timedelta(hours=STALE_HOURS)
    refused = refused_at(folder, also) if state == 'ok' else None
    if refused:
        state = 'REFUSED'
        alarms.append(f'Claude Code refuses this account (last {day(refused)} {refused.astimezone():%H:%M}): after '
                      'paying, press Log in and send one message there')
        five = week = window(None, now)   # its old numbers say nothing about an account nobody can start on
    plan_days = None
    if slot.get('plan_ends'):
        try:
            plan_days = (date.fromisoformat(slot['plan_ends']) - now.astimezone().date()).days
        except ValueError:
            alarms.append(f'plan_ends is no date: {slot["plan_ends"]}')
    wl = week['left']
    if plan_days is not None and plan_days < 0:
        alarms.append(f'plan ended {-plan_days} days ago')
    if state != 'ok':
        burn = []  # nothing to burn until the login is right: the alarm comes first
    elif plan_days is not None and plan_days >= 0:
        if plan_days <= BURN_PLAN_DAYS and (wl is None or wl >= BURN_MIN_LEFT):
            burn.append(f'plan ends in {plan_days} days' + (f' with {wl:.0f}% of the week left' if wl is not None else ''))
    wr = when(week['resets_at'])
    if state == 'ok' and wr and not week['reset_passed'] and wl is not None and wl >= BURN_MIN_LEFT \
            and wr - now <= timedelta(hours=BURN_WEEK_HOURS):
        burn.append(f'week resets in {int((wr - now).total_seconds() // 3600)} h with {wl:.0f}% unused')
    out.update(login=login, login_state=state, seen=seen.isoformat() if seen else None, stale=stale, usage_from=usage_from,
               five=five, week=week, plan_days_left=plan_days, alarms=alarms, burn=burn)
    return out


def status(now: datetime | None = None, registry: Path = REGISTRY, everyday: Path | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    reg = read_json(registry) or {}
    also = reg.get('also_read', [])
    regs = reg.get('slots', [])
    # every other slot folder counts too: a slot logged in as another account carries that account's numbers
    slots = [slot_status(s, now, [*also, *(o['folder'] for o in regs if o is not s and o.get('folder'))]) for s in regs]
    pool = plan_advice(slots, now)
    mine = (login_of(everyday or EVERYDAY) or '').lower()
    same = next((s['id'] for s in regs if mine and (s.get('email') or '').lower() == mine), None)
    return {'now': now.isoformat(), 'slots': slots, 'pool': pool, 'recommended': recommend(slots), 'everyday': same}


def refresh_usage(registry: Path | None = None) -> dict:
    """POST /api/refresh-usage (TASK-785): ask every logged-in slot's account for its usage now (usage.py).
    {failed: {slot id: why}}; a slot with no folder or login is not asked (its row says so), and a refused account
    gives no numbers: neither is a failure."""
    logins = {}
    for s in (read_json(registry or REGISTRY) or {}).get('slots', []):
        folder = Path(s['folder'])
        login = login_of(folder) if folder.is_dir() else None
        if login:
            logins[s['id']] = (folder, login)
    failed = usage_ask.refresh(logins)
    refused = {s['id'] for s in status()['slots'] if s['login_state'] == 'REFUSED'}
    return {'failed': {k: v for k, v in failed.items() if k not in refused}}


# --- TASK-653 owner items 1-4 + the burn next step (owner 2 Dec 2026) ---------------------------------------------
# Owner fact (seen twice): renewing a plan does NOT reset the 5-hour or week timers; a renewed dry account still waits
# for its old reset. So a fresh start = a clean account (timers full or reset), never a renewed dry one.
EMPTY_LEFT = 1            # a window with less than this % left is empty
SPENT_LEFT = 5            # under this % usable an account is spent: never recommended (owner 3 Dec: 1% left is spent)
CLEAN_LEFT = 99           # both windows at least this full (or reset): a clean account, no usage left over
LAST_CHANCE_DAYS = 14     # the "resets before the plan ends" line shows when the plan ends within this many days
POOL_TARGET = 3           # usable accounts the owner keeps going at any time
WEEK = timedelta(days=7)


def day(d) -> str:
    """'8 Dec' (a datetime is shown in local time)."""
    if isinstance(d, datetime):
        d = d.astimezone()
    return f'{d.day} {d:%b}'


def plan_end_at(s: dict, now: datetime):
    """The plan end as the start of its day, local time (the day itself is not counted as usable)."""
    try:
        d = date.fromisoformat(s.get('plan_ends') or '')
    except ValueError:
        return None
    return datetime.combine(d, datetime.min.time(), now.astimezone().tzinfo)


def usable_view(s: dict) -> dict:
    """Item 1: usable = min(5h left, week left). Empty = grey, next chance = the reset of the (later) empty window."""
    f, w = s['five']['left'], s['week']['left']
    if f is None or w is None:
        return {'usable': None, 'grey': False, 'next_chance': None}
    use = min(f, w)
    grey = use < EMPTY_LEFT
    empty = [x['resets_at'] for x in (s['five'], s['week']) if x['left'] < EMPTY_LEFT and x['resets_at']]
    return {'usable': use, 'grey': grey, 'next_chance': max(empty, key=when) if grey and empty else None}


def last_chance(s: dict, now: datetime):
    """Item 2: does the next week reset (and the 5h reset) come before the plan ends?"""
    end = plan_end_at(s, now)
    if end is None or end <= now or end - now > timedelta(days=LAST_CHANCE_DAYS):
        return None
    fr = when(s['five']['resets_at'])
    five_before = s['five']['reset_passed'] or (fr is not None and fr < end)
    wr = when(s['week']['resets_at'])
    if s['week']['reset_passed'] or wr is None:
        return {'week_resets': None, 'five_before_end': five_before,
                'text': f'plan ends {day(end)}; the week has no reset time yet (full or unused): use it before then'}
    n = 0 if wr >= end else (end - wr) // WEEK + 1
    if n == 0:
        text = f'week resets {day(wr)}, plan ends {day(end)}: no reset before the plan ends, what is left now is all'
    else:
        text = f'week resets {day(wr)}, plan ends {day(end)}: ' + ('one more window' if n == 1 else f'{n} more windows')
    if not five_before:
        text += '; the 5h window does not reset before then either'
    return {'week_resets': n, 'five_before_end': five_before, 'text': text}


def renew_advice(s: dict, now: datetime):
    """Item 3: the week is empty and the plan ends before it is back: renewing buys nothing until that reset."""
    end, wr, wl = plan_end_at(s, now), when(s['week']['resets_at']), s['week']['left']
    if end is None or wr is None or wl is None or wl >= EMPTY_LEFT or s['week']['reset_passed'] or end > wr:
        return None
    return (f'plan ends {day(end)}, week back {day(wr)}: do not renew (a renewed plan still waits for this week reset), '
            f'start a new account')


def pool_state(s: dict) -> str:
    """Item 4: active / cooling / ending / lapsed / fresh ('off' = a login problem, see the alarm)."""
    pd = s['plan_days_left']
    if s['login_state'] != 'ok':
        return 'off'
    if pd is not None and pd < 0:
        return 'lapsed'
    if s['grey']:
        return 'cooling'
    if pd is not None and pd <= BURN_PLAN_DAYS:
        return 'ending'
    return 'fresh' if s['seen'] is None else 'active'


def name(s: dict) -> str:
    return s.get('label') or s['id']


def plan_advice(slots: list, now: datetime) -> dict:
    """Adds usable/grey/next_chance, last_chance, advice, state/back_at/clean and burn_next to each slot; returns the
    pool: the next account to switch on (fresh or clean, never a dry one), which to swap out and when."""
    for s in slots:
        s.update(usable_view(s))
        known = s['login_state'] == 'ok'   # a login problem: its numbers are someone else's or none, so no advice
        s['last_chance'] = last_chance(s, now) if known else None
        s['advice'] = renew_advice(s, now) if known else None
        s['state'] = pool_state(s)
        s['back_at'] = s['next_chance'] if s['state'] == 'cooling' else None
        full = all(x['left'] is not None and x['left'] >= CLEAN_LEFT for x in (s['five'], s['week']))
        s['clean'] = s['state'] == 'fresh' or (s['state'] == 'active' and full)
    cands = [s for s in slots if s['clean']]
    cands.sort(key=lambda s: (s['state'] != 'fresh', -(s['plan_days_left'] if s['plan_days_left'] is not None else -1)))
    pick = None
    if cands:
        c = cands[0]
        pick = {'id': c['id'], 'label': name(c),
                'why': 'fresh: not used yet, full timers' if c['state'] == 'fresh' else 'clean: both timers full'}
    # in use = running with usage on it (a clean one stands by: it is the pick, not counted twice)
    in_use = sum(1 for s in slots if s['state'] in ('active', 'ending') and not s['clean'])
    ending = sorted((s for s in slots if s['state'] == 'ending'), key=lambda s: s['plan_days_left'])
    cooling = sorted((s for s in slots if s['state'] == 'cooling'), key=lambda s: -when(s['back_at']).timestamp()
                     if s['back_at'] else 0)
    swap = None
    if ending:
        e = ending[0]
        swap = {'id': e['id'], 'label': name(e),
                'when': f'when its plan ends {day(plan_end_at(e, now))} (or its week runs dry first)'}
    elif cooling:
        c = cooling[0]
        back = when(c['back_at'])
        swap = {'id': c['id'], 'label': name(c),
                'when': 'now: dry until ' + (f'{day(back)} {back.astimezone():%H:%M}' if back else 'its reset')}
    for s in slots:
        s['burn_next'] = burn_next(s, pick)
    if pick and in_use < POOL_TARGET:
        text = f'{in_use} of {POOL_TARGET} in use: switch on {pick["label"]} now'
    elif pick:
        text = f'{in_use} of {POOL_TARGET} in use; next to switch on: {pick["label"]}'
    else:
        text = f'{in_use} of {POOL_TARGET} in use; no clean account to switch on: add a new one'
    return {'target': POOL_TARGET, 'in_use': in_use, 'pick': pick, 'swap_out': swap, 'text': text}


def burn_next(s: dict, pick):
    """The burn flag's next step (owner: "burn, then switch to a clean account"), plain about how urgent it is."""
    if not s['burn']:
        return None
    pd = s['plan_days_left']
    if pd is None or pd > BURN_PLAN_DAYS or pd < 0:
        return {'to': None, 'urgency': 'steady', 'text': 'use it before the week resets; this account goes on after'}
    urgency = 'today' if pd == 0 else 'soon' if pd <= 2 else 'steady'
    how = {'today': 'last day: burn now', 'soon': 'burn now', 'steady': 'burn steadily'}[urgency]
    if pick and pick['id'] != s['id']:
        return {'to': pick['id'], 'urgency': urgency, 'text': f'{how}, then switch to {pick["label"]} ({pick["why"]})'}
    return {'to': None, 'urgency': urgency,
            'text': f'{how}; no clean account to switch to after: start a new account before '
                    f'{day(date.fromisoformat(s["plan_ends"]))}'}


URGENCY = {'today': 0, 'soon': 1, 'steady': 2}


def usable_now(s: dict) -> float | None:
    """min(5h left, week left) over the windows that are known; 100 for an account never seen (not used yet: full);
    None when it was seen but no window is known."""
    known = [x for x in ((s.get('five') or {}).get('left'), (s.get('week') or {}).get('left')) if x is not None]
    if known:
        return min(known)
    return 100.0 if s.get('seen') is None else None


def recommend(slots: list, floor: float = SPENT_LEFT, burn_first: bool = True) -> dict | None:
    """THE recommended account to put work on now: one rule for the page, Start agent and Start driver (3 Dec 2026:
    App.jsx best(), pool.pick and launch.best_slot disagreed). Only a slot logged in as the registry says, not lapsed,
    not spent (usable >= floor: SPENT_LEFT for new work; launch.py asks again with EMPTY_LEFT for work already
    running, TASK-720). Accounts whose usage is known come before one whose usage is not (owner 3 Dec:
    an account with no numbers was recommended while it was spent). Then the first one that should burn (last day,
    then soon, then steady; skipped with burn_first=False: running work on the last percent wants room), then the most
    usable now, then the most week left. pool.pick stays a different question: the next CLEAN account to switch on.
    {id, label, usable, why} or None."""
    def wl(s):
        v = (s.get('week') or {}).get('left')
        return -1 if v is None else v
    ok = []
    for s in slots:
        u = usable_now(s)
        if s.get('login_state') != 'ok' or s.get('state') == 'lapsed' or (u is not None and u < floor):
            continue
        urg = URGENCY.get((s.get('burn_next') or {}).get('urgency'), 2) if s.get('burn') else 3
        if not burn_first:
            urg = 0
        ok.append(((u is None, urg, -(u if u is not None else -1), -wl(s)), s, u))
    if not ok:
        return None
    _, s, u = min(ok, key=lambda t: t[0])
    if s.get('burn'):
        why = (s.get('burn_next') or {}).get('text') or s['burn'][0]
    elif u is None:
        why = 'logged in; usage not known yet'
    else:
        why = f'{u:.0f}% usable now (the lower of 5h and week)'
    return {'id': s['id'], 'label': name(s), 'usable': u, 'why': why}


def split_topic(s: str) -> tuple[str, str | None]:
    """'text #Topic' -> ('text', 'Topic'): the topic is one final word after a single space and '#'.
    Any other '#' (issue #5, a lone '#', a topic with no text before it) stays text."""
    m = re.match(r'^(.*\S) #([^\s#]+)$', s)
    return (m.group(1), m.group(2)) if m else (s, None)


# The forms people type by hand: '- [ ] t', '- [X] t', '* [ ] t', '+ t', '- t' (not done), '-[ ] t', indented. '---' is no item.
HAND_ITEM = re.compile(r'^\s*[-*+](?:\s+|(?=\[))(?:\[( |x|X)\]\s*)?(.*)$')


def parse_todo(text: str) -> dict:
    """TODO.md -> {'head': text before the first '## ' part (title, intro, kept as is),
    'parts': [{'name', 'items': [{'text', 'done', 'topic': str|None}], 'other': [lines that are no item]}]}.
    An item line is '- [ ] text' or '- [ ] text #Topic', or any hand form in HAND_ITEM (written back as '- [ ] text').
    Blank lines are dropped; a later writer puts head and 'other' back."""
    head: list[str] = []
    parts: list[dict] = [{'name': n, 'items': [], 'other': []} for n in TODO_PARTS]
    cur = None
    for line in text.lstrip('﻿').splitlines():                      # a BOM (Notepad) must not hide the first '## '
        if line.startswith('## '):
            name = line[3:].strip()
            cur = next((p for p in parts if p['name'].lower() == name.lower()), None)
            if cur is None:
                cur = {'name': name, 'items': [], 'other': []}
                parts.append(cur)
            continue
        if cur is None:
            head.append(line)
            continue
        m = HAND_ITEM.match(line)
        if m and m.group(2).strip():
            text, topic = split_topic(m.group(2).strip())
            cur['items'].append({'text': text, 'done': (m.group(1) or ' ') != ' ', 'topic': topic})
        elif line.strip():
            cur['other'].append(line)
    return {'head': '\n'.join(head).strip('\n'), 'parts': parts}


def read_todo(path: Path | None = None) -> dict:
    try:
        return parse_todo((path or TODO).read_text(encoding='utf-8'))
    except OSError:
        return parse_todo('')


def render_todo(td: dict) -> str:
    """The parsed shape -> TODO.md text: head, then per part '## Name', its items, its other lines, a blank line between.
    Parts the file never had and that are empty are left out (the four standard parts are always written)."""
    blocks = [td['head']] if td['head'] else []
    for p in td['parts']:
        if p['name'] not in TODO_PARTS and not p['items'] and not p['other']:
            continue
        lines = [f"## {p['name']}"] + [f"- [{'x' if i['done'] else ' '}] {i['text']}" + (f" #{i['topic']}" if i.get('topic') else '')
                                                     for i in p['items']] + p['other']
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks) + '\n'


TODO_LOCK = threading.Lock()


def todo_action(path: Path, req: dict) -> dict:
    """One change at a time: two requests at once would each read the old list and one change would be lost."""
    with TODO_LOCK:
        return _todo_action(path, req)


def _todo_action(path: Path, req: dict) -> dict:
    """Apply {op: add|tick|move, part, text|index|to} to the file at path and return the new list.
    ValueError (file untouched) for anything unclear. Written to a temp file, then replaced."""
    td = read_todo(path)
    part = next((p for p in td['parts'] if p['name'] == req.get('part')), None)
    if part is None:
        raise ValueError('unknown part')
    op = req.get('op')
    if op == 'add':
        text = req.get('text')
        if not isinstance(text, str) or not text.strip() or '\n' in text or '\r' in text:
            raise ValueError('text must be one non-empty line')
        text, topic = split_topic(text.strip())                           # 'text #Topic' works in the one input
        if req.get('topic') is not None:                                  # an explicit field wins
            topic = req['topic']
            if not isinstance(topic, str) or not re.fullmatch(r'[^\s#]+', topic):
                raise ValueError('topic must be one word')
        if re.fullmatch(r'#[^\s#]+', text):
            raise ValueError('text must be more than a topic')
        part['items'].insert(0, {'text': text, 'done': False, 'topic': topic})    # newest at the top of the part
    elif op in ('tick', 'move'):
        i = req.get('index')
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(part['items']):
            raise ValueError('no such item')
        if req.get('text') is not None and req['text'] != part['items'][i]['text']:   # the page's copy is old
            raise ValueError('the list changed since the page read it; it is reloaded, try again')
        if op == 'tick':
            part['items'][i]['done'] = not part['items'][i]['done']
        else:
            dest = next((p for p in td['parts'] if p['name'] == req.get('to')), None)
            if dest is None:
                raise ValueError('unknown target part')
            if dest is not part:
                dest['items'].insert(0, part['items'].pop(i))
    else:
        raise ValueError('unknown op')
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(render_todo(td), encoding='utf-8', newline='\n')
    tmp.replace(path)
    return read_todo(path)


def needs_you(acc: dict, bl: dict, drv: dict, hand: list | None = None) -> list[dict]:
    """The Needs you strip: everything waiting on the owner, one item each, most pressing kind first.
    {kind, text, card?, account?, job?, actions?}. Kinds: login, decide (a driver decision), review, blocked, swap,
    burn, handoff (one nobody continued yet), driver_report (red suite, main clash, other driver questions)."""
    out = []
    for s in acc['slots']:
        if s.get('login_state') != 'ok':
            what = 'Claude Code refuses it' if s.get('login_state') == 'REFUSED' else s.get('login_state')
            out.append({'kind': 'login', 'account': s['id'], 'text': f"{name(s)}: {what}",
                        'actions': ['login']})
    for d in drv['decisions']:
        if d['kind'] in ('parked', 'full_live'):
            out.append({'kind': 'decide', 'card': d['card'], 'job': d['job'], 'text': d['text'], 'at': d['at'],
                        'decision': d['kind'], 'actions': d['actions']})
    for c in bl['waiting_on_you']:
        out.append({'kind': 'review' if c['status'] == 'Awaiting Review' else 'blocked', 'card': c['n'],
                    'text': f"TASK-{c['n']} {c['title']}"})
    sw = acc['pool'].get('swap_out')
    if sw:
        out.append({'kind': 'swap', 'account': sw['id'], 'text': f"swap out {sw['label']} {sw['when']}"})
    for s in acc['slots']:
        if s.get('burn_next') and s['burn_next']['urgency'] in ('today', 'soon'):
            out.append({'kind': 'burn', 'account': s['id'], 'text': f"{name(s)}: {s['burn_next']['text']}"})
    for h in hand or []:
        if not h['continued']:
            out.append({'kind': 'handoff', 'handoff': h['id'], 'card': h['card'], 'at': h['at'],
                        'text': (f"TASK-{h['card']} " if h['card'] is not None else '') + f"handoff: {h['title']}",
                        'actions': ['continue']})
    for d in drv['decisions']:
        if d['kind'] not in ('parked', 'full_live'):
            out.append({'kind': 'driver_report', 'card': d['card'], 'text': d['text'], 'at': d['at'],
                        'report': d['kind']})
    return out


def stuck_needs() -> list[dict]:
    """Needs you lines for stuck work (watch.py): each run over its time, died or quiet driver; stale claims as one."""
    import watch
    found = watch.stuck()
    out = [{'kind': 'stuck', 'report': s['kind'], 'job': s.get('name'), 'card': s.get('card'), 'text': s['text'],
            'at': s.get('at')} for s in found if s['kind'] != 'stale_claim']
    claims = [s for s in found if s['kind'] == 'stale_claim']
    if claims:
        out.append({'kind': 'stuck', 'report': 'stale_claim', 'cards': sorted(c['card'] for c in claims if c.get('card')),
                    'text': f"{len(claims)} card claim{'s' if len(claims) > 1 else ''} left by sessions that are gone "
                            f"(out/claims: {', '.join(f'TASK-{c}' for c in sorted(x['card'] for x in claims if x.get('card'))[:6])}"
                            f"{', ...' if len(claims) > 6 else ''})"})
    return out


def _agent_term():
    """The agent_term module (launch.AGENT_TERM), loaded from its file; None when it is missing or not running."""
    import importlib.util
    import launch
    spec = importlib.util.spec_from_file_location('agent_term', launch.AGENT_TERM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod if mod.running() else None


AGENT_WORDS = {'done': 'FINISHED', 'ask': 'WAITING', 'stopped': 'WAITING', 'closed': 'CLOSED', 'died': 'DIED',
               'ended': 'ENDED', 'handoff': 'HANDED OFF'}


def agent_needs() -> list[dict]:
    """TASK-690 (AGENT-TABS-SPEC 4.2, 4.3): agent reports with no parent tab left to type them into (a top-level agent
    finished, asks, died, ...): agent_term's GET /api/needs, as Needs you items {kind: 'agent', need, tab, name, event,
    text, file, at, actions}. The owner dismisses one with POST /api/agent-needs-done {id: need}. [] when agent_term
    is not running or fails (it never breaks the hub)."""
    try:
        mod = _agent_term()
        found = mod._call('/api/needs', timeout=2) if mod else []
    except Exception:   # noqa: BLE001  a broken or missing agent_term must not break the hub
        return []
    out = []
    for n in found:
        first = next((ln for ln in str(n.get('text') or '').splitlines()[1:] if ln.strip()), '')
        word = AGENT_WORDS.get(n.get('event'), n.get('event'))
        out.append({'kind': 'agent', 'need': n.get('id'), 'tab': n.get('tab'), 'name': n.get('name'),
                    'event': n.get('event'), 'file': n.get('file'), 'at': n.get('at'), 'actions': ['dismiss'],
                    'text': f"agent {n.get('tab')} \"{n.get('name')}\" {word}" + (f': {first.strip()}' if first else '')})
    return out


def agent_needs_done(body: dict) -> tuple[int, dict]:
    """POST /api/agent-needs-done {id}: the owner dealt with an agent report; agent_term forgets it."""
    nid = str(body.get('id') or '')
    if not re.fullmatch(r'[\w.-]{1,120}', nid):
        return 400, {'error': 'id must be a Needs you agent item id'}
    try:
        mod = _agent_term()
        if not mod:
            return 503, {'error': 'the agent terminal app is not running'}
        return 200, mod._call('/api/needs-done', {'id': nid}, timeout=5)
    except Exception as e:   # noqa: BLE001
        return 502, {'error': f'agent_term: {e}'}


def held_needs() -> list[dict]:
    """TASK-720: starts refused because no account had room (launch.load_held), as Needs you items {kind: 'held', need,
    card, text, at, actions}. The owner dismisses one with POST /api/held-done {id: need}."""
    import launch
    return [{'kind': 'held', 'need': h['id'], 'card': h.get('card'), 'at': h.get('at'), 'actions': ['dismiss'],
             'text': str(h.get('line') or 'a start is held: no account has room')} for h in launch.load_held()]


def held_done(body: dict) -> tuple[int, dict]:
    """POST /api/held-done {id}: the owner dealt with a held start."""
    import launch
    hid = str(body.get('id') or '')
    if not re.fullmatch(r'[0-9a-f]{1,40}', hid):
        return 400, {'error': 'id must be a Needs you held item id'}
    launch.drop_held(hid)
    return 200, {'ok': True}


def state(now: datetime | None = None) -> dict:
    """GET /api/state: the same picture as the page, as JSON, for the page and for every session at its start:
    accounts (with the one recommended account), the Needs you list, drivers, backlog tiles, the to-do Now part."""
    import backlog
    import drivers
    import sessions
    acc = status(now)
    hand = sessions.handoffs()
    labels = {s['id']: s.get('label') or s['id'] for s in acc['slots']}
    sess = sessions.sessions(tabs=sessions.live_tabs(), labels=labels)
    bl = backlog.summary()
    card_status = {str(c['n']): c['status'] for c in bl['cards'] if not c.get('archived')}
    drv = drivers.drivers(acc['slots'], card_status)
    todo = read_todo()
    now_part = next((p for p in todo['parts'] if p['name'] == 'Now'), {'items': []})
    return {
        'now': acc['now'],
        'recommended': acc['recommended'],
        'needs_you': needs_you(acc, bl, drv, hand) + held_needs() + stuck_needs() + agent_needs(),
        'accounts': acc,
        'drivers': [{k: d[k] for k in ('card', 'state', 'jobs', 'pause', 'account', 'card_status')}
                    | {'decisions': len(d['decisions'])} for d in drv['drivers']],
        'backlog': {'tiles': bl['tiles'], 'ready': bl['ready'][:10]},
        'todo_now': [i for i in now_part['items'] if not i['done']],
        'on_card': sessions.on_card(sess),
        'handoffs': [h for h in hand if not h['continued']][:10],
    }


NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fill(s: str, state: dict) -> str:
    """'{port}' -> state['port']; KeyError for a placeholder the state does not have."""
    return re.sub(r'\{(\w+)\}', lambda m: urllib.parse.quote(str(state[m.group(1)]), safe=''), s)


def on_loopback(url: str) -> bool:
    u = urllib.parse.urlsplit(url)
    return u.scheme == 'http' and u.hostname in LOOPBACK


PLACES = ('agents',)
# view/add/rename: TASK-679 grid + names; parent: a row moved under another (the terminal server's tree)
USES = ('accounts', 'theme', 'shown', 'tablist', 'select', 'close', 'view', 'add', 'rename', 'parent')
GIVES = ('sheet', 'tab', 'needs', 'open', 'tabs')


def plugin_status(path: Path) -> dict:
    """One plug-in file -> {id, name, order, start, running, page (only when running), why (when not), error}."""
    d = read_json(path)
    out = {'id': path.stem, 'name': path.stem, 'order': 0, 'start': None, 'running': False, 'page': None,
           'why': None, 'error': None, 'place': None, 'uses': [], 'gives': []}
    if not isinstance(d, dict):
        out.update(error=f'{path.name} is not a JSON object')
        return out
    out.update(name=str(d.get('name') or path.stem), start=d.get('start'))
    if isinstance(d.get('order'), (int, float)) and not isinstance(d.get('order'), bool):
        out['order'] = d['order']
    if d.get('place') in PLACES:
        out['place'] = d['place']
    for k, known in (('uses', USES), ('gives', GIVES)):
        if isinstance(d.get(k), list):
            out[k] = [x for x in d[k] if x in known]
    missing = [k for k in ('name', 'page', 'start') if not isinstance(d.get(k), str) or not d[k].strip()]
    if missing:
        out.update(error=f'{path.name}: missing {", ".join(missing)}')
        return out
    state = {}
    if d.get('state'):
        sp = Path(d['state'])
        sp = sp if sp.is_absolute() else path.parent / sp
        state = read_json(sp)
        if not isinstance(state, dict):
            out.update(why=f'no state file {sp}')
            return out
    try:
        page, alive = fill(d['page'], state), fill(d.get('alive') or d['page'], state)
    except KeyError as e:
        out.update(why=f'the state file has no {e.args[0]}')
        return out
    if not on_loopback(page) or not on_loopback(alive):
        out.update(error=f'{path.name}: page and alive must be http://127.0.0.1 or http://localhost')
        return out
    where = urllib.parse.urlsplit(alive).netloc
    try:
        with NO_PROXY.open(alive, timeout=ALIVE_S) as r:
            body, code = r.read(100_000), r.status
    except urllib.error.HTTPError as e:
        body, code = b'', e.code
    except (OSError, ValueError, urllib.error.URLError) as e:
        out.update(why=f'no answer from {where} ({getattr(e, "reason", e)})')
        return out
    if code != 200:
        out.update(why=f'{where} answered {code}')
        return out
    match = d.get('alive_match')
    if isinstance(match, dict):
        try:
            got = json.loads(body)
        except ValueError:
            got = None
        if not (isinstance(got, dict) and all(got.get(k) == v for k, v in match.items())):
            out.update(why=f'{where} answers, but it is not this tool')
            return out
    out.update(running=True, page=page)
    return out


def plugins(folder: Path | None = None) -> dict:
    """Every plugins/*.json, read fresh (a new file shows on the next call, a removed one is gone)."""
    files = sorted((folder or PLUGINS).glob('*.json'))
    with ThreadPoolExecutor(max_workers=8) as ex:
        found = list(ex.map(plugin_status, files)) if files else []
    found.sort(key=lambda p: (p['order'], p['name'].lower()))
    return {'plugins': found}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(DIST), **k)

    def log_message(self, *a):
        pass

    def send_response(self, code, message=None):
        self.status = code      # for end_headers
        super().send_response(code, message)

    def end_headers(self):
        """The page's own files (TASK-718, 10 Dec 2026): index.html and the root files are asked again every time
        (no-cache: 304 if unchanged), else Chrome takes a month-old index.html from its cache without asking and the
        hub opened by a plain navigation runs an old build (the owner's tab ran a bundle without the trace for 5 h).
        Vite's /assets/ files carry a hash in their name, so they never change and are kept. Only a file that was
        served (200/304): a 404 kept for a year (a load while the build writes dist) left the page empty and no
        reload asked again. /api sets its own."""
        if self.command in ('GET', 'HEAD') and not self.path.startswith('/api/'):
            path = self.path.split('?')[0]
            if self.status == 404:
                cache = 'no-store'
            elif path.startswith('/assets/') and self.status in (200, 304):
                cache = 'public, max-age=31536000, immutable'
            else:
                cache = 'no-cache'
            self.send_header('Cache-Control', cache)
        super().end_headers()

    def send_json(self, code, obj):
        body = json.dumps(obj).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def refuse(self, code, obj):
        """send_json for a request turned away before its body was read: read and drop the body first. Closing with
        it unread resets the connection on Windows, and the sender gets WinError 10053 in place of the answer. Bounded:
        at most 1 MB, and 2 s of waiting for a sender that promised more than it sends."""
        try:
            left = min(int(self.headers.get('Content-Length') or 0), 1_000_000)
            self.connection.settimeout(2)
            while left > 0:
                chunk = self.rfile.read1(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except (ValueError, OSError):
            pass
        self.send_json(code, obj)

    def api_allowed(self, method) -> bool:
        """Every /api route answers only this hub's own page: Host must be 127.0.0.1/localhost on our port (no DNS
        rebinding: the accounts carry login emails), an Origin if sent must be the same, and a POST must be JSON (a
        cross-site form or fetch cannot send that without a preflight this server never answers). Answers the refusal
        itself and returns False."""
        port = self.server.server_address[1]
        origin = self.headers.get('Origin')
        if not self.own_host() or (origin and origin not in {f'http://{h}:{port}' for h in LOOPBACK}):
            self.refuse(403, {'error': 'host'})
            return False
        if method == 'POST' and (self.headers.get('Content-Type') or '').split(';')[0].strip().lower() != 'application/json':
            self.refuse(415, {'error': 'send JSON'})
            return False
        return True

    def body(self, limit=200_000) -> dict:
        """The JSON object sent. ValueError for a bad length (a negative one meant reading until the socket closed),
        a body over the limit (refused, never cut off) or anything but an object."""
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            raise ValueError('bad Content-Length') from None
        if n < 0:
            raise ValueError('bad Content-Length')
        if n > limit:
            raise ValueError(f'body too long (over {limit} bytes)')
        req = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
        if not isinstance(req, dict):
            raise ValueError('body must be an object')
        return req

    def query(self) -> dict:
        return {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}

    def handoff_api(self):
        """POST /api/handoff {text, card?, account?} (sessions.py): a new handoff file; never overwrites."""
        import sessions
        try:
            self.send_json(200, sessions.write_handoff(self.body()))
        except (ValueError, UnicodeDecodeError) as e:    # SessionError is a ValueError
            self.send_json(400, {'error': str(e)})
        except OSError as e:
            self.send_json(500, {'error': str(e)})

    def from_tab(self) -> dict:
        """{parent, parent_server} when the process asking runs inside an agent terminal tab, else {}. Owner 5 Dec 2026
        "parent-child relationship should be a programmatic thing": what the request names does not count then. The
        terminal server finds the tab (GET /api/caller). A browser sends Origin: the owner's click is never a tab's."""
        if self.headers.get('Origin'):
            return {}
        try:
            mod = _agent_term()
            r = mod._call(f'/api/caller?from={self.client_address[1]}&to={self.server.server_address[1]}',
                          timeout=3) if mod else {}
            return {'parent': r['tab'], 'parent_server': r['server']} if r.get('tab') else {}
        except Exception:   # noqa: BLE001  an older, busy or broken agent_term: the request stays as it came
            return {}

    def launch_api(self, method, login=False):
        """GET/POST /api/launch (TASK-655, Start agent) and POST /api/login (Log in a slot: a tab on its folder where
        the owner types /login); the logic is in launch.py. Guarded by api_allowed."""
        import launch
        if method == 'GET':
            self.send_json(200, launch.options(status(), query=self.query()))
            return
        try:
            req = self.body(100_000)
            if not login:
                req.update(self.from_tab())
            self.send_json(200, (launch.login if login else launch.launch)(req, status()))
        except launch.LaunchError as e:
            self.send_json(502 if isinstance(e, launch.LaunchFailed) else 400, {'error': str(e)})
        except (ValueError, UnicodeDecodeError) as e:
            self.send_json(400, {'error': str(e)})

    def pick_folder_api(self):
        """POST /api/pick-folder {start?} (folderpick.py): the Windows folder dialog for the Folder box's Browse."""
        import folderpick
        try:
            req = self.body(10_000)
            self.send_json(200, folderpick.pick(req.get('start') if isinstance(req.get('start'), str) else None))
        except (ValueError, UnicodeDecodeError) as e:
            self.send_json(400, {'error': str(e)})
        except folderpick.PickError as e:
            self.send_json(502, {'error': str(e)})

    def driver_api(self):
        """POST /api/driver {card, op: start|pause|go|finish|drop|yes, why?, account?, job?} (drivers.py)."""
        import drivers
        try:
            self.send_json(200, drivers.act(self.body(100_000), status()))
        except (ValueError, UnicodeDecodeError) as e:   # DriverError is a ValueError
            self.send_json(400, {'error': str(e)})

    def safely(self, fn):
        """Any error a route did not expect is a JSON 500 with its reason (traceback in the server console), never a
        dropped connection the page can only call a network error."""
        try:
            fn()
        except ConnectionError:
            pass
        except Exception as e:   # noqa: BLE001 - the last line of defence for one request
            import traceback
            traceback.print_exc()
            try:
                self.send_json(500, {'error': f'{type(e).__name__}: {e}'})
            except OSError:
                pass

    def do_POST(self):
        self.safely(self.route_post)

    def do_GET(self):
        self.safely(self.route_get)

    def route_post(self):
        route = self.path.split('?')[0]
        if route not in ('/api/launch', '/api/login', '/api/todo', '/api/driver', '/api/handoff', '/api/pick-folder',
                         '/api/agent-needs-done', '/api/held-done', '/api/trace', '/api/refresh-usage'):
            self.refuse(404, {'error': 'no such route'})
            return
        if not self.api_allowed('POST'):
            return
        if route == '/api/trace':   # TASK-718: the page's gray-hub trace line (graytrace.py)
            import graytrace
            try:
                self.send_json(200, graytrace.page(self.body(4_000)))
            except (ValueError, UnicodeDecodeError) as e:
                self.send_json(400, {'error': str(e)})
            return
        if route in ('/api/agent-needs-done', '/api/held-done'):   # TASK-690 / 720: dismiss a Needs you item
            try:
                done = held_done if route == '/api/held-done' else agent_needs_done
                self.send_json(*done(self.body(10_000)))
            except (ValueError, UnicodeDecodeError) as e:
                self.send_json(400, {'error': str(e)})
            return
        if route in ('/api/launch', '/api/login'):
            self.launch_api('POST', login=route == '/api/login')
            return
        if route == '/api/refresh-usage':
            self.send_json(200, refresh_usage())
            return
        if route == '/api/driver':
            self.driver_api()
            return
        if route == '/api/handoff':
            self.handoff_api()
            return
        if route == '/api/pick-folder':
            self.pick_folder_api()
            return
        try:
            self.send_json(200, todo_action(TODO, self.body(100_000)))
        except (ValueError, UnicodeDecodeError) as e:
            self.send_json(400, {'error': str(e)})
        except OSError as e:
            self.send_json(500, {'error': str(e)})

    def own_host(self) -> bool:
        """The request names this hub itself (127.0.0.1 / localhost on our port): no DNS rebinding to a foreign name."""
        port = self.server.server_address[1]
        return self.headers.get('Host') in {f'{h}:{port}' for h in LOOPBACK}

    def route_get(self):
        route = self.path.split('?')[0]
        if route.startswith('/api/') and not self.api_allowed('GET'):
            return
        if route == '/api/plugins':
            self.send_json(200, plugins())
            return
        if route == '/api/launch':
            self.launch_api('GET')
            return
        if route in ('/api/accounts', '/api/todo'):
            self.send_json(200, status() if route == '/api/accounts' else read_todo())
            return
        if route == '/api/state':
            self.send_json(200, state())
            return
        if route in ('/api/sessions', '/api/handoffs'):
            import sessions
            q = self.query()
            try:
                if route == '/api/handoffs':
                    self.send_json(200, {'handoffs': sessions.handoffs(card=q.get('card'), text=q.get('text') == '1')})
                else:
                    labels = {s['id']: s.get('label') or s['id'] for s in status()['slots']}
                    ss = sessions.sessions(tabs=sessions.live_tabs(), labels=labels)
                    self.send_json(200, {'sessions': ss, 'on_card': sessions.on_card(ss)})
            except ValueError as e:
                self.send_json(400, {'error': str(e)})
            return
        if route == '/api/costs':
            import costs
            self.send_json(200, costs.api())
            return
        if route == '/api/board':
            import board
            self.send_json(200, board.BOARD.status())
            return
        if route == '/api/backlog':
            import backlog
            self.send_json(200, backlog.summary())
            return
        if route == '/api/drivers':
            import backlog
            import drivers
            cs = {str(c['n']): c['status'] for c in backlog.summary()['cards'] if not c['archived']}
            self.send_json(200, drivers.drivers(status()['slots'], cs))
            return
        if route.startswith('/api/'):
            self.send_json(404, {'error': 'no such route'})
            return
        if not (DIST / 'index.html').is_file():
            body = b'The hub app is not built yet: cd app; npm install; then py -3 tests/run.py page (in the hub folder)'
            self.send_response(503)
            self.send_header('Content-Type', 'text/plain')
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def main(argv):
    global PLUGINS
    port, rest, it = PORT, [], iter(argv)
    for a in it:
        key = a.lower().lstrip('-')
        if key in ('port', 'plugins'):
            v = next(it, None)
            if v is None:
                print(f'-{key} needs a value'); return 2
            if key == 'port':
                if not (v.isascii() and v.isdigit()):
                    print(f'-port needs a number, not {v!r}'); return 2
                port = int(v)
            else:
                PLUGINS = Path(v).resolve()
        else:
            rest.append(key)
    flags = set(rest)
    if 'help' in flags or 'h' in flags:
        print(__doc__)
        return 0
    if 'json' in flags:
        print(json.dumps(status(), indent=1))
        return 0
    url = f'http://127.0.0.1:{port}/'
    ThreadingHTTPServer.allow_reuse_address = False  # Windows would let a second hub listen on the same port
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        import costs
        costs.start_background()   # spend per card from the transcripts: one scan now, then new bytes every 2 minutes
        import graytrace
        graytrace.start()          # TASK-718: the gray-hub trace (page beats, Windows display/power events, Chrome)
        import board
        board.BOARD.start()        # the Backlog.md board the Backlog tab frames: started if down, kept running
    except OSError:
        print(f'hub already running: {url}')
        if 'noopen' not in flags:
            webbrowser.open(url)
        return 0
    print(f'hub: {url}  (Ctrl+C stops)')
    if 'noopen' not in flags:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
