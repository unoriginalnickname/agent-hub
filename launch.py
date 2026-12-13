"""launch.py: Start agent from the hub (TASK-655, owner 2 Dec 2026: "the default should be lean, so I can just say start
agent. And the default should be just to start it in the development folder").

A launch = one Claude Code session in PowerShell 7, as a tab in the app "Agent terminals" (ADR-001 option F: a tab
add creates no OS window, so nothing takes the focus). Three choices, each with a default:
  folder   default F:/development (any existing folder)
  profile  default the "default" of profiles.json (lean); a profile is one entry there, no code change
  account  default the best clean slot of accounts.json (who has room: running_work); the session gets CLAUDE_CONFIG_DIR=<slot folder> in its own
           environment only. The one write to an account folder: the launch folder is marked trusted in its
           .claude.json (owner 4 Dec 2026: agents he started sat at "trust this folder?"; "prevent that from happening
           ever again"), the same way fallout start-agent.py does (TASK-700). A profile's settings go to --settings.
Every launch appends one JSON line to launch.log next to this file.

  py -3 launch.py -Show [-Profile x] [-Folder d] [-Account a]   print the command a launch would run, start nothing
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import os
import sys
import threading
import time
import uuid
from pathlib import Path

import onpath

HERE = Path(__file__).resolve().parent
PROFILES = HERE / 'profiles.json'
LOG = HERE / 'launch.log'
RUNS = HERE / 'launch-runs'                 # per launch: settings.json when the profile has settings
HELD = HERE / 'held.json'                   # TASK-720: starts refused because no account had room (Needs you)
RUNNING_STATUSES = ('In Progress', 'Awaiting Review')   # board statuses of a card whose work is going on
DEFAULT_FOLDER = 'F:/development'
CARD_FOLDER = 'F:/development/fallout'        # a session started from a card works in the backlog's project
EVERYDAY = Path.home() / '.claude'          # the owner's everyday login: in no slot, never used by a hub session
AGENT_TERM = Path(os.environ.get('HUB_AGENT_TERM') or 'F:/development/tools/agent_term.py')
# mark_trusted (TASK-700) lives in the Fallout ftools until TASK-683 moves it to tools\; loaded by path like agent_term
FTOOLS = Path(os.environ.get('HUB_FTOOLS') or 'F:/development/fallout/tools/ftools.py')
# Variables that belong to ONE start (TASK-782): an agent tab has them set, a start made from it must not hand them on.
START_ENV = ('HUB_PROMPT', 'HUB_CARD', 'HUB_HANDOFF')
SESSION_ENV = ('CLAUDECODE', 'CLAUDE_CODE_', 'CLAUDE_PID', 'CLAUDE_EFFORT', 'AI_AGENT', 'CLAUDE_CONFIG_DIR')
FIELDS = {'id': str, 'label': str, 'about': str, 'extends': str, 'tools': list, 'skills': bool, 'mcp': list,
          'plugin_dirs': list, 'settings': dict, 'env': dict, 'args': list}


class LaunchError(ValueError):
    """A request that cannot be launched (unknown profile/account, no folder): the caller's mistake."""


class LaunchFailed(LaunchError):
    """The request was fine, the terminal tab did not open."""


class Held(LaunchError):
    """No account has room for this start: nothing was started. item = what Needs you lists."""

    def __init__(self, text: str, item: dict):
        super().__init__(text)
        self.item = item


def load_profiles(path: Path | None = None) -> dict:
    """profiles.json -> {'default': id, 'profiles': [resolved profile]}; 'extends' is applied (the child's fields win).
    LaunchError for a broken file, an unknown field type, an unknown or circular extends."""
    path = path or PROFILES
    try:
        d = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as e:
        raise LaunchError(f'{path.name}: {e}') from e
    raw = d.get('profiles') if isinstance(d, dict) else None
    if not isinstance(raw, list) or not raw:
        raise LaunchError(f'{path.name}: no "profiles" list')
    by_id = {}
    for p in raw:
        if not isinstance(p, dict) or not isinstance(p.get('id'), str) or not p['id'].strip():
            raise LaunchError(f'{path.name}: every profile needs an "id"')
        for k, v in p.items():
            if k in FIELDS and not isinstance(v, FIELDS[k]):
                raise LaunchError(f'{path.name}: profile {p["id"]}: {k} must be a {FIELDS[k].__name__}')
        by_id[p['id']] = p

    def resolve(pid, seen=()):
        if pid in seen:
            raise LaunchError(f'{path.name}: extends loops through {pid}')
        p = by_id.get(pid)
        if p is None:
            raise LaunchError(f'{path.name}: extends names no profile {pid}')
        base = resolve(p['extends'], seen + (pid,)) if p.get('extends') else {}
        out = {'tools': None, 'skills': True, 'mcp': [], 'plugin_dirs': [], 'settings': {}, 'env': {}, 'args': []}
        out.update({k: v for k, v in base.items() if k not in ('id', 'label', 'about', 'extends')})
        out.update({k: v for k, v in p.items() if k != 'extends'})
        out.setdefault('label', pid)
        return out

    profiles = [resolve(p['id']) for p in raw]
    default = d.get('default') if d.get('default') in by_id else profiles[0]['id']
    return {'default': default, 'profiles': profiles}


def best_slot(slots: list[dict], running: bool = False) -> str | None:
    """The default account: the hub's one rule, server.recommend (login ok, not lapsed or dry; burn first, then the
    most usable now). running (work already going, running_work): when no slot passes that, the one with the most room
    of those with anything left (burn does not count there: a successor on the last percent stops at once).
    None when no slot can take the work."""
    from server import EMPTY_LEFT, recommend
    r = recommend(slots) or (recommend(slots, EMPTY_LEFT, burn_first=False) if running else None)
    return r['id'] if r else None


def named_slot(slots: list[dict], wanted: str) -> dict | None:
    """The slot a request names: its id, or the number accounts.py prints ('-Account 2' is account2)."""
    return (next((s for s in slots if s['id'] == wanted), None)
            or next((s for s in slots if str(s.get('driver_flag') or '').split()[-1:] == [wanted]), None))


def running_work(req: dict, sf: dict) -> bool:
    """TASK-720: a start that carries on work already going (a relay, a handoff, a worker, reviewer or fix agent of a
    card the board shows as running) may use an account's last few percent. Anything else is new work and needs
    server.SPENT_LEFT. Nothing starts on an account with less than server.EMPTY_LEFT in either window."""
    if req.get('relay') or sf['kind'] == 'continue':
        return True
    if sf['card'] is None:
        return False
    import sessions
    return sessions.card_of(sf['card']).get('status') in RUNNING_STATUSES


def clock(at) -> str:
    """'12 Dec 09:00', local time."""
    from server import day
    return f'{day(at)} {at.astimezone():%H:%M}'


def no_room(slot: dict, floor: float) -> tuple:
    """Why a slot cannot take a start that needs floor % left: (words, when it can again or None)."""
    from server import when
    if slot.get('login_state') != 'ok':
        return not_ok_reason(slot), None
    if slot.get('state') == 'lapsed':
        return 'its plan has ended', None
    words, times = [], []
    for key, window in (('five', '5 hours'), ('week', 'week')):
        w = slot.get(key) or {}
        left = w.get('left')
        if left is not None and left < floor:
            at = when(w.get('resets_at'))
            words.append(f'{window} {left:.0f}% left' + (f' until {clock(at)}' if at else ' (no reset time known)'))
            times.append(at)
    return ', '.join(words), max(times) if times and all(times) else None


def held_key(card, kind, folder, relay=False, message=None) -> str:
    """One held item per piece of work: a card and its kind; with no card the start itself (its folder, relay or not,
    and the message as asked for, before with_finish), so only a retry of the SAME start replaces or clears it."""
    if card is not None:
        return f'{card}|{kind}|'
    asked = hashlib.sha1((message or '').encode('utf-8', 'replace')).hexdigest()[:12]
    return f"None|{'relay' if relay else kind}|{folder}|{asked}"


def held_start(req: dict, sf: dict, folder: str, slots: list[dict], floor: float, key: str) -> Held:
    """The report of a start no account can take: what is held, why per account, and which is back first."""
    if sf['card'] is None:
        what = ('the hand-off of the agent in ' if req.get('relay') else 'a new agent in ') + folder
    else:
        word = 'hand-off' if req.get('relay') else {'review': 'review', 'continue': 'handoff'}.get(sf['kind'], 'work')
        what = f"TASK-{sf['card']} {word}"
    rows = [(s.get('label') or s['id'], *no_room(s, floor)) for s in slots]
    back = min(((at, label) for label, _, at in rows if at), default=None)
    first = f'first one back: {back[1]}, {clock(back[0])}' if back else 'no time known for an account to be back'
    text = (f'HELD: {what}: nothing was started, no account has room (this start needs {floor}% left in both the 5 '
            'hours and the week).\n' + ''.join(f'  {label}: {why}\n' for label, why, _ in rows)
            + f'{first[0].upper()}{first[1:]}.\n'
            'It is listed in the hub (needs_you in /api/state). Do not retry by naming an account; tell whoever started you.')
    return Held(text, {'key': key, 'card': sf['card'],
                       'line': f'HELD {what}: no account has room; {first}'})


_held_lock = threading.Lock()


def load_held(path: Path | None = None) -> list[dict]:
    """The held starts, oldest first; [] for no file or a broken one."""
    try:
        d = json.loads((path or HELD).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [h for h in d if isinstance(h, dict) and h.get('id')] if isinstance(d, list) else []


def change_held(change, path: Path | None = None):
    """Rewrite the held list as change(list), one writer at a time. A failed write is not an error: the starter has the
    report."""
    path = path or HELD
    with _held_lock:
        old = load_held(path)
        new = change(old)
        if new == old:
            return
        try:
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(new, indent=1), encoding='utf-8')
            os.replace(tmp, path)
        except OSError:
            pass


def hold(item: dict):
    """List a held start; trying the same work again replaces its item."""
    new = dict(item, id=uuid.uuid4().hex[:12], at=time.strftime('%Y-%m-%d %H:%M:%S'))
    change_held(lambda old: [h for h in old if h.get('key') != item['key']] + [new])


def drop_held(hid: str):
    change_held(lambda old: [h for h in old if h['id'] != hid])


def not_ok_reason(slot: dict) -> str:
    """Why a slot cannot start (its login state and the hub's alarm about it)."""
    state = slot.get('login_state') or 'login unknown'
    if state == 'REFUSED':   # TASK-725: the alarm says what happened and how to get it back
        return next((a for a in slot.get('alarms') or [] if 'refuses' in a), 'Claude Code refuses this account')
    alarm = next((a for a in slot.get('alarms') or [] if 'login' in a.lower() or 'folder' in a.lower()), '')
    return alarm if alarm and state.lower() in alarm.lower() else (f'{state}: {alarm}' if alarm else state)


def login_hint(slot: dict) -> str:
    return f"log in as {slot['email']}" if slot.get('email') else 'put its email in accounts.json, then log in'


def slot_folder(slot: dict) -> str:
    """The slot's own config folder, the only CLAUDE_CONFIG_DIR a hub session may get. Refused: empty, relative,
    the everyday C:/Users/<me>/.claude (or anything inside it): owner 3 Dec 2026, "They shouldn't be touching my
    regular terminal login"."""
    raw = str(slot.get('folder') or '').strip()
    p = Path(raw)
    if not raw or not p.is_absolute():
        raise LaunchError(f"{slot.get('id')}: its folder in accounts.json must be a full path, not {raw!r}")
    norm, every = os.path.normcase(os.path.abspath(p)), os.path.normcase(os.path.abspath(EVERYDAY))
    if norm == every or norm.startswith(every + os.sep):
        raise LaunchError(f"{slot.get('id')}: {raw} is the everyday login folder; a hub session never uses it")
    return str(p)


def session_env(config_dir: str, extra: dict | None = None) -> dict:
    """The environment of a tab the hub opens: this process's, minus every session marker (a hub started from inside
    a Claude session must not mark the new one a child, load CLAUDE_CODE_PLUGIN_DIRS, or hand on its own
    CLAUDE_CONFIG_DIR), plus a profile's env, plus CLAUDE_CONFIG_DIR = the slot folder (always last: a profile cannot
    move it)."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(SESSION_ENV) and k.upper() not in START_ENV}
    env.update({str(k): str(v) for k, v in (extra or {}).items() if not str(k).upper() == 'CLAUDE_CONFIG_DIR'})
    env['CLAUDE_CONFIG_DIR'] = config_dir
    return env


def options(status: dict, profiles_path: Path | None = None, query: dict | None = None) -> dict:
    """What the page's launch area shows: the choices and their defaults. With ?card=N[&kind=work|review] or
    ?handoff=id: the sheet for that card (its folder, the drafted first message, who is on it already)."""
    try:
        pr = load_profiles(profiles_path)
        profiles, default, error = pr['profiles'], pr['default'], None
    except LaunchError as e:
        profiles, default, error = [], None, str(e)
    slots = status.get('slots', [])
    return {'folder': DEFAULT_FOLDER,
            'profile': default,
            'profiles': [{'id': p['id'], 'label': p['label'], 'about': p.get('about', '')} for p in profiles],
            'account': best_slot(slots),
            'accounts': [{'id': s['id'], 'label': s.get('label') or s['id'], 'state': s.get('login_state'),
                          'email': s.get('email'), 'login': s.get('login'),
                          'startable': s.get('login_state') == 'ok',
                          'reason': None if s.get('login_state') == 'ok' else not_ok_reason(s),
                          'login_hint': login_hint(s)}
                         for s in slots],
            'error': error} | sheet(query or {})


def sheet(query: dict) -> dict:
    """The Work on this / Review / Continue sheet for GET /api/launch?card=N&kind=...|handoff=id; {} without one."""
    if not query.get('card') and not query.get('handoff'):
        return {}
    import sessions
    try:
        sf = start_from({k: query.get(k) for k in ('card', 'kind', 'handoff')})
    except LaunchError as e:
        return {'sheet_error': str(e)}
    on = sessions.on_card(sessions.sessions(tabs=sessions.live_tabs())).get(str(sf['card']), []) if sf['card'] else []
    c = sessions.card_of(sf['card']) if sf['card'] is not None else {}
    return {'title': c.get('title'), 'card_status': c.get('status'),'folder': CARD_FOLDER if sf['card'] is not None else DEFAULT_FOLDER, 'card': sf['card'], 'kind': sf['kind'],
            'handoff': sf['handoff'], 'message': sf['message'], 'on_card': on}


# PowerShell reads all four of these as a single quote, not only the ASCII one: each is doubled, or a card title with
# "owner’s" would end the string and run the rest as code (found 3 Dec 2026).
PS_QUOTES = "'‘’‚‛"


def ps_quote(s: str) -> str:
    return "'" + ''.join(c + c if c in PS_QUOTES else c for c in str(s)) + "'"


def pwsh() -> str:
    p = Path(os.environ.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WindowsApps' / 'pwsh.exe'
    return str(p) if p.is_file() else (onpath.which('pwsh') or r'C:\Program Files\PowerShell\7\pwsh.exe')


def claude_args(profile: dict, base: Path, run_dir: Path | None = None) -> list[str]:
    """The claude arguments a profile means. --strict-mcp-config always: only the profile's own MCP servers load."""
    def where(p):
        q = Path(p)
        return str(q if q.is_absolute() else (base / q).resolve())
    a = []
    if profile.get('tools') is not None:
        a += ['--tools', ','.join(profile['tools'])]
    a.append('--strict-mcp-config')
    for m in profile.get('mcp') or []:
        a += ['--mcp-config', where(m)]
    for d in profile.get('plugin_dirs') or []:
        a += ['--plugin-dir', where(d)]
    if profile.get('skills') is False:
        a.append('--disable-slash-commands')
    if profile.get('settings'):
        if run_dir is None:
            raise LaunchError('a profile with settings needs a run folder')
        run_dir.mkdir(parents=True, exist_ok=True)
        f = run_dir / 'settings.json'
        f.write_text(json.dumps(profile['settings'], indent=1), encoding='utf-8')
        a += ['--settings', str(f)]
    return a + [str(x) for x in profile.get('args') or []]


MODELS = ('haiku', 'sonnet', 'opus', 'fable')
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')


def sized(args: list, req: dict) -> list:
    """The request's model / effort ({model, effort}, each optional) replace the profile's --model / --effort (owner
    4 Dec 2026: "conserve tokens ... agents need to be appropriately put to a reasonable complexity"). LaunchError for
    a name outside MODELS / EFFORTS (a claude model id claude-<family>-... is also taken)."""
    for key, flag, ok in (('model', '--model', lambda v: v in MODELS or re.fullmatch(r'claude-[a-z]+-[\w.-]+', v)),
                          ('effort', '--effort', lambda v: v in EFFORTS)):
        v = req.get(key)
        if v in (None, ''):
            continue
        if not isinstance(v, str) or not ok(v):
            raise LaunchError(f'{key} must be one of {", ".join(MODELS if key == "model" else EFFORTS)}')
        out, i = [], 0
        while i < len(args):   # drop the profile's own value of this flag
            if args[i] == flag:
                i += 2
                continue
            out.append(args[i])
            i += 1
        args = out + [flag, v]
    return args


def start_from(req: dict) -> dict:
    """The card part of a request (sessions.py): {card, kind, handoff, message} -> {card: n|None, kind, handoff: id|None,
    message: str|None}. A card or handoff with no message gets the drafted one; a message alone is sent as is.
    LaunchError for an unknown card or handoff, a bad kind, an empty or too long message."""
    import sessions
    try:
        h = sessions.get_handoff(req['handoff']) if req.get('handoff') else None
        cn = req.get('card') if req.get('card') not in (None, '') else (h or {}).get('card')
        card = sessions.card_of(cn) if cn is not None else None
        kind = req.get('kind') or ('continue' if h else 'work' if card else None)
        if kind is not None and kind not in sessions.KINDS:
            raise sessions.SessionError(f'kind must be one of {", ".join(sessions.KINDS)}')
        if kind == 'continue' and not h:
            raise sessions.SessionError('continue needs a handoff')
        msg = req.get('message')
        if msg is None and kind:
            msg = sessions.first_message(kind, card, h)
        msg = sessions.clean_message(msg) if msg is not None else None
    except sessions.SessionError as e:
        raise LaunchError(str(e)) from e
    return {'card': card['n'] if card else None, 'kind': kind, 'handoff': h['id'] if h else None, 'message': msg}


def relay_command(folder: str, profile: str, model=None, effort=None, card=None) -> str:
    """TASK-706: the command an agent at its context limit runs to start the agent that takes its place (start.py
    -Relay), sized like itself, in its folder, on its card; the hub picks the account again."""
    start = str(HERE / 'start.py').replace('\\', '/')
    folder = str(folder).replace('\\', '/')
    flags = [f'-Folder "{folder}"', f'-Profile {profile}']
    flags += [f'{flag} {v}' for flag, v in (('-Model', model), ('-Effort', effort), ('-Card', card)) if v]
    return f'py -3 {start} -Relay {" ".join(flags)} -Message "<your job as you got it, and where your Next notes are>"'


STANDING = '## Standing role (never -Done)'   # a message with this line keeps its own ending rules (with_finish)


OPENING_MARK = '## Context (added by the hub start)'

OPENING = (OPENING_MARK + '\n'
           'This is not an eval. It is real work on a real project, and you are a co-creator of it, not a test subject. '
           'What came before you is in the project\'s git log and its dated decision logs; check it yourself.\n'
           'Inside your job you may read, run and change what the job needs without asking. Ask only when the job is '
           'unclear or an action cannot be undone.\n'
           'Test and review come after you: a mistake is caught and fixed, and that is the normal path for all work, the '
           'owner\'s too. Try the good solution, not only the safe small one, and say what you are unsure of in your '
           'report instead of holding back in the work.\n'
           'You may look past your job: read, try and prototype beyond it, on trust, up to about a fifth of the run. '
           'Keep your change inside the job, and bring what you find back in your report as proposals.\n'
           'In anything you write (notes, reviews, reports), say what is wrong in the work, never who failed; what is '
           'written in a file shapes every agent that reads it later.\n'
           'In your report, say whether the work seemed worth doing and what you would have wanted to be given. If many '
           'say it did not matter, the owner changes the project, the jobs or the story.')


def with_opening(message: str) -> str:
    """Model-welfare opening (driver/MODEL-WELFARE.md, "The opening"; owner 12 Dec 2026 "gör det"): every agent's first
    message starts with what it may trust, so it spends no effort guarding itself. Only what is true today: no project
    story, job count or freedoms yet (those need the driver). Added once, also for a relay's successor and a standing
    role."""
    if OPENING_MARK in message:
        return message
    return OPENING + '\n\n' + message


def with_finish(message: str, name: str, relay_cmd: str, relay: bool = False) -> str:
    """TASK-690 (AGENT-TABS-SPEC 1.7, 4.3; owner 4 Dec 2026 "this needs to be standard for all"): the first message
    says how to finish: report with agent_report.py (-Done / -Ask; it reaches whoever started the agent, else the
    owner's Needs you), then the end line; at the context limit the relay command (TASK-706) and the hand-off line. A
    message that mentions agent_report.py is kept, except a relay's (relay): a successor always gets its own block,
    under its own name, or the chain would stop with it. A STANDING role's message (the orchestrator, owner 5 Dec 2026)
    is always kept, relay or not: it never finishes, and a -Done block would close its tab."""
    if STANDING in message:
        return message
    if not relay and 'agent_report.py' in message:
        return message
    rep = str(AGENT_TERM.parent / 'agent_report.py').replace('\\', '/')
    return (message.rstrip() + '\n\n## Finish (added by the hub start)\n'
            f'When you are done, run: py -3 {rep} -Done "what changed, the proof, what you are unsure of"\n'
            '(it reaches whoever started you, else the owner). Then end your last message with the line:\n'
            f'AGENT {name}: END\n'
            f'To ask something and wait for the answer: py -3 {rep} -Ask "the question, word for word"\n'
            'Hand over only when the context meter tells you to (a "CONTEXT <n>k: time for a ... hand-off" line) or '
            'Claude Code warns that the context is nearly full; never early on your own count (the window is 1M '
            'tokens). Then hand your place to a next agent: write your report with a clear Next '
            'section, put a short Next: on the card, then run this with your own words for -Message (leave it out only '
            'if your job says not to start a successor):\n'
            f'{relay_cmd}\n'
            'It starts the next agent in your place (same parent, same level, also at the depth limit) and tells '
            'whoever started you. Whether it worked or not, then end your last message with the line:\n'
            'HANDOFF: context limit')


def card_label(n) -> str:
    """'TASK-676 HUB-TAB-TREE' from the card's title (its short name is the part before ' - ')."""
    import sessions
    try:
        title = sessions.card_of(n).get('title') or ''
    except sessions.SessionError:
        title = ''
    short = re.sub(r'^TASK-\d+\s*', '', title).split(' - ')[0].strip()
    return f'TASK-{n} {short[:40]}'.strip()


def parent_of(req: dict) -> tuple[str, str]:
    """(parent tab, its server) from {parent, parent_server}, or ('', ''). An agent that starts an agent through the
    hub sends its own AGENT_TERM_TAB and AGENT_TERM_SERVER, so the new tab sits under it in the agent list (owner 4 Dec
    2026: "always make it start like the way i want"). The Start button sends none: a top-level agent. LaunchError
    for a malformed one; agent_term itself drops a parent from another server or a tab that is gone."""
    tab, server = req.get('parent'), req.get('parent_server')
    if tab in (None, ''):
        return '', ''
    if not isinstance(tab, str) or not re.fullmatch(r'[\w-]{1,80}', tab):
        raise LaunchError('parent must be a tab id (AGENT_TERM_TAB)')
    if not isinstance(server, str) or not re.fullmatch(r'\d{1,5}:\d{1,10}', server):
        raise LaunchError('parent_server must be the AGENT_TERM_SERVER of the parent tab (port:pid)')
    return tab, server


def build(req: dict, status: dict, profiles_path: Path | None = None, run_dir: Path | None = None) -> dict:
    """{folder, profile, account, model, effort, card, kind, handoff, message, parent, parent_server, relay} (each optional) -> {name, argv,
    cwd, env, profile, account, folder, card, kind, handoff, parent, parent_server}. With a card the folder defaults to the Fallout project and the session gets
    HUB_CARD=<n>; the first message goes to claude as its prompt. LaunchError for an unknown profile, account, card or
    handoff, or a folder that does not exist."""
    sf = start_from(req)
    parent, parent_server = parent_of(req)
    pr = load_profiles(profiles_path)
    base = (profiles_path or PROFILES).parent
    pid = req.get('profile') or pr['default']
    profile = next((p for p in pr['profiles'] if p['id'] == pid), None)
    if profile is None:
        raise LaunchError(f'no profile {pid!r}')
    folder = str(req.get('folder') or (CARD_FOLDER if sf['card'] is not None else DEFAULT_FOLDER)).strip()
    fp = Path(folder)
    if not fp.is_absolute() or not fp.is_dir():
        raise LaunchError(f'no such folder {folder!r} (give a full path)')
    from server import EMPTY_LEFT, SPENT_LEFT, usable_now
    slots = status.get('slots', [])
    running = running_work(req, sf)
    floor = EMPTY_LEFT if running else SPENT_LEFT
    wanted = str(req.get('account') or '')
    key = held_key(sf['card'], sf['kind'], str(fp), bool(req.get('relay')), sf['message'])   # before with_finish
    if wanted:
        slot = named_slot(slots, wanted)
        if slot is None:
            raise LaunchError(f'no account {wanted!r}')
    else:
        aid = best_slot(slots, running)
        slot = next((s for s in slots if s['id'] == aid), None)
        if slot is None:
            if not slots:
                raise LaunchError('no account slot in accounts.json')
            raise held_start(req, sf, str(fp), slots, floor, key)
    if slot.get('login_state') != 'ok':
        raise LaunchError(f"{slot.get('label') or slot['id']} cannot start: {not_ok_reason(slot)}; "
                          f"press Log in ({login_hint(slot)})")
    left = usable_now(slot)
    if left is not None and left < EMPTY_LEFT:   # a named account with nothing left: never started on
        if best_slot(slots, running) is None:
            raise held_start(req, sf, str(fp), slots, floor, key)
        raise LaunchError(f"{slot.get('label') or slot['id']} has no room: {no_room(slot, EMPTY_LEFT)[0]}; nothing "
                          'was started: leave -Account out and the hub picks one')
    config_dir = slot_folder(slot)
    tag = f" TASK-{sf['card']}" if sf['card'] is not None else ''
    # the tab name is what the owner reads in the agent list: the card (number and short name) or the folder, and the
    # time; the account is the planet beside it, the profile is in launch.log (owner 4 Dec 2026: names were all alike)
    name = f"{card_label(sf['card']) if sf['card'] is not None else (fp.name or str(fp))} · {time.strftime('%H:%M')}"
    if sf['message']:
        sf['message'] = with_opening(with_finish(sf['message'], name,
                                    relay_command(folder, pid, req.get('model'), req.get('effort'), sf['card']),
                                    bool(req.get('relay'))))
    run_id = f"hub-{profile['id']}-{slot['id']}{tag.replace(' ', '-')}-{time.strftime('%H%M%S')}"
    args = sized(claude_args(profile, base, run_dir or RUNS / run_id), req)
    # the prompt first: claude's --tools and --mcp-config take several values and would swallow a prompt after them
    prompt = [sf['message']] if sf['message'] else []
    # The prompt never enters the command text: it travels in HUB_PROMPT and is passed as a variable, so no text in a
    # card or an edited message can end a quote and run as code. The variable is removed before claude starts.
    take = "$p = $env:HUB_PROMPT; Remove-Item Env:HUB_PROMPT; " if prompt else ''
    # PSModulePath emptied for claude: a PowerShell 7 module path breaks the 5.1 scripts its hooks start (TASK-395).
    cmd = (take + "$m = $env:PSModulePath; $env:PSModulePath = ''; & claude " + ('$p ' if prompt else '')
           + ' '.join(ps_quote(x) for x in args) + '; $env:PSModulePath = $m')
    extra = dict(profile.get('env') or {})
    if prompt:
        extra['HUB_PROMPT'] = prompt[0]
    if sf['card'] is not None:
        extra['HUB_CARD'] = str(sf['card'])
    if sf['handoff']:
        extra['HUB_HANDOFF'] = sf['handoff']
    env = session_env(config_dir, extra)
    return {'name': name, 'argv': [pwsh(), '-NoLogo', '-NoExit', '-WorkingDirectory', str(fp), '-Command', cmd],
            'cwd': str(fp), 'env': env, 'profile': profile['id'], 'account': slot['id'], 'folder': str(fp),
            'claude_args': prompt + args, 'card': sf['card'], 'kind': sf['kind'], 'handoff': sf['handoff'],
            'message': sf['message'], 'parent': parent, 'parent_server': parent_server,
            'relay': bool(req.get('relay')), 'held_key': key}


def login_build(req: dict, status: dict) -> dict:
    """{account} -> the Log in tab: plain claude (no MCP server, so nothing else starts) on the slot folder, in
    F:/development; the owner types /login there and logs in with the registry email shown in the tab title and the
    first line. This never runs /login or /logout and never writes the folder itself (claude does, when the owner
    logs in). Any login state may log in (that is how a WRONG LOGIN or not-logged-in slot is fixed)."""
    slots = status.get('slots', [])
    aid = req.get('account')
    slot = next((s for s in slots if s['id'] == aid), None)
    if slot is None:
        raise LaunchError(f'no account {aid!r}')
    config_dir = slot_folder(slot)
    email = slot.get('email') or '(no email in accounts.json)'
    label = slot.get('label') or slot['id']
    name = f'log in {label} as {email}'
    args = ['--strict-mcp-config']
    say = (f"Log in {label} as {email}: a new folder walks you through setup and login; otherwise type /login. Pick the "
           f"subscription login and sign in in the browser as {email}. "
           f"This tab uses {config_dir} only (CLAUDE_CONFIG_DIR); your everyday login is not touched.")
    cmd = (f"Write-Host {ps_quote(say)} -ForegroundColor Yellow; "
           "$m = $env:PSModulePath; $env:PSModulePath = ''; & claude " + ' '.join(ps_quote(x) for x in args)
           + '; $env:PSModulePath = $m')
    folder = DEFAULT_FOLDER if Path(DEFAULT_FOLDER).is_dir() else str(Path.home())
    return {'name': name, 'argv': [pwsh(), '-NoLogo', '-NoExit', '-WorkingDirectory', folder, '-Command', cmd],
            'cwd': folder, 'env': session_env(config_dir), 'account': slot['id'], 'email': slot.get('email'),
            'claude_args': args}


def login(req: dict, status: dict, opener=None, log: Path | None = None) -> dict:
    """Open the Log in tab; one line in launch.log either way. {ok, tab, name, account, email} or LaunchError."""
    b = login_build(req, status)
    tab, why = (opener or agent_term_open)(b['name'], b['argv'], b['cwd'], b['env'])
    write_log({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'name': b['name'], 'login': b['account'], 'tab': tab,
               'error': why or None, 'argv': b['argv']}, log)
    if not tab:
        raise LaunchFailed(f'the terminal tab did not open: {why}')
    return {'ok': True, 'tab': tab, 'name': b['name'], 'account': b['account'], 'email': b['email']}


def write_log(line: dict, log: Path | None = None):
    try:
        with open(log or LOG, 'a', encoding='utf-8') as f:
            f.write(json.dumps(line) + '\n')
    except OSError:
        pass


def trust_folder(config_dir, folder) -> str:
    """Mark folder trusted on the account in config_dir before its claude starts, so no tab ever waits at the "trust
    this folder?" question (ftools.mark_trusted, TASK-700: the folder and its git root / a worktree's main repo root,
    written safely while other sessions write the file). Returns 'already' | 'marked' | 'no-file' | 'failed: <why>';
    never raises: a launch still opens its tab, and the reason is in launch.log."""
    try:
        spec = importlib.util.spec_from_file_location('ftools_hub_trust', FTOOLS)
        if spec is None or not FTOOLS.is_file():
            return f'failed: no ftools.py at {FTOOLS}'
        ft = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ft)
        return ft.mark_trusted(config_dir, folder)
    except Exception as e:  # noqa: BLE001 - a failed mark must not stop the start; it is logged
        return f'failed: {type(e).__name__}: {e}'


def agent_term_open(name, argv, cwd, env, parent='', parent_server='', agent=False, relay=False):
    """Open a tab in the app "Agent terminals" (starts its windowless server if needed; opens no window). With a parent
    the tab opens as that tab's child (TASK-676 tree); without one it is a top-level tab. The parent is always given
    here, never left to open_tab: open_tab takes it from this process's AGENT_TERM_TAB, and a hub server restarted from
    inside an agent tab inherits that tab's id, which made every Start button agent that tab's child (owner 4 Dec 2026).
    agent: the tab is an agent (TASK-690): with no parent it reports to the owner (finished, waiting, died: Needs you).
    relay: the new tab takes the parent tab's place (start.py -Relay): the terminal server moves that tab's children
    and role to it in the step that opens it."""
    spec = importlib.util.spec_from_file_location('agent_term', AGENT_TERM)
    if spec is None or not AGENT_TERM.is_file():
        return None, f'no agent_term.py at {AGENT_TERM}'
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ok, why = mod.ensure_server()
    if not ok:
        return None, why
    try:
        r = mod._call('/api/open', {'name': name, 'argv': list(argv), 'cwd': cwd, 'env': env,
                                    'parent': parent, 'parent_server': parent_server, 'agent': bool(agent),
                                    'relay': bool(relay)})
    except (OSError, ValueError) as e:
        return None, f'agent_term open failed: {e}'
    return (r['id'], '') if r.get('id') else (None, r.get('error') or 'no tab id')


def writer_refusal(folder, card, kind, relay, log: Path | None = None, tabs=None) -> str:
    """TASK-711 one writer per branch: why a work start of `card` in `folder` is refused (a live agent already works in
    that card worktree: by its tab folder, or this launch.log names it as a work start of the card), or ''. The check
    is tools\\writer_check.py, the one function every starter uses; missing = no check. A review or relay passes."""
    try:
        spec = importlib.util.spec_from_file_location(
            'writer_check_launch', Path(os.environ.get('WRITER_CHECK_PY') or AGENT_TERM.with_name('writer_check.py')))
        wc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wc)
    except Exception:   # noqa: BLE001 - a missing check never blocks a start
        return ''
    return wc.refusal(folder, kind or 'work', bool(relay), tabs, card, log or LOG)


def launch(req: dict, status: dict, opener=None, profiles_path: Path | None = None, log: Path | None = None,
           tabs=None) -> dict:
    """Build and open the tab; one line in launch.log either way. {ok, tab, name, ...} or LaunchError (also TASK-711:
    a second work agent for a card worktree a live agent works in; tabs = a fake tab list for tests)."""
    try:
        b = build(req, status, profiles_path)
    except Held as e:
        hold(e.item)
        raise
    why = writer_refusal(b['folder'], b['card'], b['kind'], b['relay'], log, tabs)
    if why:
        raise LaunchError(why)
    trust =trust_folder(b['env']['CLAUDE_CONFIG_DIR'], b['folder'])   # before claude starts: it never asks
    kw = {'parent': b['parent'], 'parent_server': b['parent_server']} if b['parent'] else {}
    kw['agent'] = True   # TASK-690 4.3: every hub start is an agent; a top-level one reports to the owner
    if b['relay'] and b['parent']:
        kw['relay'] = True
    tab, why = (opener or agent_term_open)(b['name'], b['argv'], b['cwd'], b['env'], **kw)
    line = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'name': b['name'], 'profile': b['profile'],
            'account': b['account'], 'folder': b['folder'], 'tab': tab, 'error': why or None, 'trust': trust,
            'argv': b['argv']}
    line.update({k: b[k] for k in ('card', 'kind', 'handoff') if b[k] is not None})
    line.update({'parent': b['parent']} if b['parent'] else {})
    write_log(line, log)
    if not tab:
        raise LaunchFailed(f'the terminal tab did not open: {why}')
    change_held(lambda old: [h for h in old if h.get('key') != b['held_key']])   # this work runs now: no longer held
    return {'ok': True, 'tab': tab, 'name': b['name'], 'profile': b['profile'], 'account': b['account'],
            'folder': b['folder'], 'card': b['card'], 'kind': b['kind'], 'handoff': b['handoff'],
            'parent': b['parent'] or None, 'trust': trust}


def main(argv):
    import server
    req, it = {}, iter(argv)
    for a in it:
        k = a.lower().lstrip('-')
        if k in ('profile', 'folder', 'account', 'card', 'kind', 'handoff', 'message'):
            req[k] = next(it, None)
        elif k != 'show':
            print(__doc__)
            return 2
    try:
        b = build(req, server.status(), run_dir=RUNS / 'show')
    except LaunchError as e:
        print(f'FAIL: {e}')
        return 1
    print(json.dumps({k: v for k, v in b.items() if k != 'env'}, indent=1))
    print('CLAUDE_CONFIG_DIR=' + b['env']['CLAUDE_CONFIG_DIR'])
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
