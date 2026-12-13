"""Spend per card, per account and per day, from the Claude Code transcripts (4 Dec 2026).

Every session leaves <account folder>/projects/<project>/<session>.jsonl (and <session>/subagents/*.jsonl); each
assistant line carries its token usage and model, each line its cwd and gitBranch. This module keeps an index in
cache/costs.json: every file is read once, then only the bytes added since (a file that shrank is read again).
Tokens are kept per day and model family and priced with fallout/tools/token_spend.py (one price table for the
whole workspace; its date is in the answer). The price is the API-equivalent estimate, not what a subscription costs.

A session belongs to a card when (first that answers):
  1. its git branch names one (fleet/task-632-b, task-598-a-stuck-job-x -> 632, 598);
  2. its folder does (worktrees/fallout/task-654-a, worktrees/hub/task-655 -> 654, 655; TASK-686; the old roots
     orca-worktrees/fallout/task-<n> and hub-worktrees/task-<n> still count);
  3. the hub started it on a card (launch.log: same account, same folder, started within 3 minutes);
  4. a driver or start-agent run lists its session id (fallout/out/agents/<name>/state.json, a name like driver-632-x).
Others count for their account and day, under no card.

  py -3 costs.py            print the summary (scans first)
  py -3 costs.py -Json      the same as /api/costs
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / 'cache' / 'costs.json'
REGISTRY = HERE / 'accounts.json'
LAUNCH_LOG = HERE / 'launch.log'
FALLOUT = Path(os.environ.get('HUB_FALLOUT', 'F:/development/fallout'))
TOKEN_SPEND = FALLOUT / 'tools' / 'token_spend.py'
AGENTS = FALLOUT / 'out' / 'agents'
EVERYDAY = Path.home() / '.claude'
KEYS = ('input', 'output', 'cache_write_5m', 'cache_write_1h', 'cache_read')
CARD_RE = re.compile(r'task-(\d+)', re.I)
AGENT_RE = re.compile(r'^(?:task|driver|loop|watcher|orch|scout)-(\d+)\b', re.I)
CHUNK = 8 << 20
VERSION = 1
LOCK = threading.Lock()
_state = {'index': None, 'scanning': False, 'scanned_at': None, 'error': None, 'took_s': None}


# ------------------------------------------------------------------------------------------------ prices
def prices():
    """(PRICES, family(), PRICE_DATE) from token_spend.py, or None when it is not there."""
    try:
        spec = importlib.util.spec_from_file_location('token_spend', TOKEN_SPEND)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.PRICES, mod.family, getattr(mod, 'PRICE_DATE', None)
    except Exception:  # noqa: BLE001 - no price table means tokens only
        return None


def family_of(model, fam_fn=None):
    m = (model or '').lower()
    if fam_fn:
        return fam_fn(m)
    return next((f for f in ('fable', 'mythos', 'opus', 'sonnet', 'haiku') if f in m), 'opus')


def usd(tokens: dict, table) -> float | None:
    """tokens = {family: [input, output, cw5m, cw1h, read]} -> $ (token_spend.summary's formula)."""
    if not table:
        return None
    total = 0.0
    for fam, t in tokens.items():
        pin, pout, pread = table.get(fam) or table.get('opus')
        total += (t[0] * pin + t[1] * pout + t[2] * pin * 1.25 + t[3] * pin * 2 + t[4] * pread) / 1e6
    return total


def parts(u: dict) -> list[int]:
    cw = int(u.get('cache_creation_input_tokens') or 0)
    split = u.get('cache_creation') if isinstance(u.get('cache_creation'), dict) else {}
    h1 = min(int(split.get('ephemeral_1h_input_tokens') or 0), cw)
    return [int(u.get('input_tokens') or 0), int(u.get('output_tokens') or 0), cw - h1, h1,
            int(u.get('cache_read_input_tokens') or 0)]


# ------------------------------------------------------------------------------------------------ files
def account_folders() -> list[tuple[str, Path]]:
    try:
        reg = json.loads(REGISTRY.read_text(encoding='utf-8-sig'))
        slots = reg.get('slots', []) if isinstance(reg, dict) else []
    except (OSError, ValueError):
        slots = []
    out = [(str(s['id']), Path(s['folder'])) for s in slots if isinstance(s, dict) and s.get('id') and s.get('folder')]
    if all(os.path.normcase(str(f)) != os.path.normcase(str(EVERYDAY)) for _, f in out):
        out.append(('everyday', EVERYDAY))
    return out


def transcripts(folder: Path):
    """(path, session id, is_subagent) of every transcript under folder/projects."""
    root = folder / 'projects'
    if not root.is_dir():
        return
    for proj in root.iterdir():
        if not proj.is_dir():
            continue
        for f in proj.iterdir():
            if f.suffix == '.jsonl' and f.is_file():
                yield f, f.stem, False
            elif f.is_dir():
                sub = f / 'subagents'
                if sub.is_dir():
                    for g in sub.glob('*.jsonl'):
                        yield g, f.name, True


def scan_file(path: Path, rec: dict, fam_fn=None) -> dict:
    """Read path from rec['off'] (a fresh rec reads it all) and add what it holds. Only whole lines are taken; a
    half-written last line is read next time."""
    size = path.stat().st_size
    if size < rec.get('off', 0):          # rewritten or cut: start again
        rec.clear()
    rec.setdefault('off', 0)
    rec.setdefault('days', {})
    rec.setdefault('recent', [])
    with open(path, 'rb') as f:
        f.seek(rec['off'])
        while True:
            data = f.read(CHUNK)
            if not data:
                break
            end = data.rfind(b'\n')
            if end < 0:
                if len(data) < CHUNK:
                    break
                rec['off'] += len(data)   # one line over 8 MB (a blob): skipped, never parsed
                continue
            for raw in data[:end].split(b'\n'):
                take_line(raw, rec, fam_fn)
            rec['off'] += end + 1
            f.seek(rec['off'])
    rec['size'] = size
    return rec


def take_line(raw: bytes, rec: dict, fam_fn=None):
    # only these lines are parsed (assistant lines also carry the branch and time): a blob line can be megabytes
    if not (b'"usage"' in raw or b'"cost-state"' in raw[:200] or (not rec.get('cwd') and b'"cwd"' in raw[:4000])):
        return
    try:
        e = json.loads(raw)
    except ValueError:
        return
    if not isinstance(e, dict):
        return
    if e.get('cwd') and not rec.get('cwd'):
        rec['cwd'] = e['cwd']
    br = e.get('gitBranch')
    if br and br != 'HEAD':
        rec['branch'] = br               # the last one wins: a session may move onto the card's branch
    ts = e.get('timestamp')
    if isinstance(ts, str):
        if not rec.get('start') or ts < rec['start']:
            rec['start'] = ts
        if not rec.get('end') or ts > rec['end']:
            rec['end'] = ts
    t = e.get('type')
    if t == 'cost-state':
        rec['lines'] = [int(e.get('totalLinesAdded') or 0), int(e.get('totalLinesRemoved') or 0)]
        return
    if t != 'assistant':
        return
    msg = e.get('message') if isinstance(e.get('message'), dict) else {}
    u = msg.get('usage')
    if not isinstance(u, dict):
        return
    mid = msg.get('id') or e.get('requestId')
    if mid:                              # one message is written as several lines with the same usage: count it once
        if mid in rec['recent']:
            return
        rec['recent'] = (rec['recent'] + [mid])[-40:]
    day = (ts or rec.get('end') or '')[:10] or 'unknown'
    fam = family_of(msg.get('model'), fam_fn)
    acc = rec['days'].setdefault(day, {}).setdefault(fam, [0, 0, 0, 0, 0])
    for i, v in enumerate(parts(u)):
        acc[i] += v


# ------------------------------------------------------------------------------------------------ cards
def card_from(rec: dict) -> tuple[int | None, str | None]:
    for how, text in (('branch', rec.get('branch')), ('folder', rec.get('cwd'))):
        m = CARD_RE.search(text or '')
        if m:
            return int(m.group(1)), how
    return None, None


def hub_launches(log: Path | None = None) -> list[dict]:
    out = []
    try:
        lines = (log or LAUNCH_LOG).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get('card') is not None and d.get('tab') and d.get('at'):
            try:
                at = datetime.strptime(d['at'], '%Y-%m-%d %H:%M:%S').astimezone(timezone.utc)
            except ValueError:
                continue
            out.append({'at': at, 'account': d.get('account'), 'folder': os.path.normcase(str(d.get('folder') or '')),
                        'card': int(d['card'])})
    return out


def agent_sessions(root: Path | None = None) -> dict[str, int]:
    """session id -> card, from every start-agent / driver run that names its card."""
    root = root or AGENTS
    out = {}
    if not root.is_dir():
        return out
    for d in root.iterdir():
        m = AGENT_RE.match(d.name)
        if not m:
            continue
        try:
            st = json.loads((d / 'state.json').read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        sid = st.get('session_id') if isinstance(st, dict) else None
        if sid:
            out[str(sid)] = int(m.group(1))
    return out


def attribute(files: dict, launches: list[dict], agents: dict[str, int]):
    """Fill card/how on each session (subagent files follow their session)."""
    sess = {}
    for key, rec in files.items():
        if not rec.get('sub'):
            sess[(rec['account'], rec['sid'])] = rec
    for rec in sess.values():
        card, how = card_from(rec)
        if card is None and rec['sid'] in agents:
            card, how = agents[rec['sid']], 'agent'
        if card is None and rec.get('start') and launches:
            try:
                st = datetime.fromisoformat(rec['start'].replace('Z', '+00:00'))
            except ValueError:
                st = None
            cwd = os.path.normcase(str(rec.get('cwd') or ''))
            for L in launches:
                if st and L['account'] == rec['account'] and L['folder'] == cwd and abs((st - L['at']).total_seconds()) < 180:
                    card, how = L['card'], 'hub'
                    break
        rec['card'], rec['how'] = card, how
    for rec in files.values():
        if rec.get('sub'):
            parent = sess.get((rec['account'], rec['sid']))
            rec['card'], rec['how'] = (parent.get('card'), parent.get('how')) if parent else card_from(rec)


# ------------------------------------------------------------------------------------------------ index
def load_index() -> dict:
    try:
        d = json.loads(CACHE.read_text(encoding='utf-8'))
        if d.get('version') == VERSION:
            return d
    except (OSError, ValueError):
        pass
    return {'version': VERSION, 'files': {}}


def save_index(idx: dict):
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_name(CACHE.name + '.tmp')
        tmp.write_text(json.dumps(idx, separators=(',', ':')), encoding='utf-8')
        tmp.replace(CACHE)
    except OSError:
        pass


def refresh(idx: dict | None = None, folders=None, fam_fn=None) -> dict:
    """Bring the index up to date: new and grown files are read (only their new part); gone files are dropped."""
    idx = idx or load_index()
    files = idx['files']
    alive = set()
    for account, folder in folders or account_folders():
        for path, sid, sub in transcripts(folder):
            key = str(path)
            alive.add(key)
            try:
                stt = path.stat()
            except OSError:
                continue
            rec = files.get(key)
            if rec and rec.get('size') == stt.st_size and rec.get('mtime') == stt.st_mtime:
                continue
            rec = rec or {}
            try:
                scan_file(path, rec, fam_fn)
            except OSError:
                continue
            rec.update({'account': account, 'sid': sid, 'sub': sub, 'mtime': stt.st_mtime})
            files[key] = rec
    for key in [k for k in files if k not in alive]:
        del files[key]
    attribute(files, hub_launches(), agent_sessions())
    return idx


# ------------------------------------------------------------------------------------------------ summary
def add(into: dict, toks: dict):
    for fam, t in toks.items():
        a = into.setdefault(fam, [0, 0, 0, 0, 0])
        for i, v in enumerate(t):
            a[i] += v


def summary(idx: dict, table=None, today: str | None = None, days: int = 14) -> dict:
    """The /api/costs answer: by card, by account (today, 7 days, all), by day (last `days`)."""
    today = today or datetime.now().strftime('%Y-%m-%d')
    t0 = datetime.strptime(today, '%Y-%m-%d')
    window = [(t0 - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(days - 1, -1, -1)]
    week = set(window[-7:])
    cards, accounts, by_day = {}, {}, {d: {} for d in window}
    for rec in idx['files'].values():
        card, acc = rec.get('card'), rec.get('account')
        A = accounts.setdefault(acc, {'all': {}, 'week': {}, 'today': {}})
        C = cards.setdefault(card, {'all': {}, 'week': {}, 'sessions': set(), 'lines': [0, 0], 'last': ''}) if card is not None else None
        for day, toks in (rec.get('days') or {}).items():
            add(A['all'], toks)
            if day in week:
                add(A['week'], toks)
            if day == today:
                add(A['today'], toks)
            if day in by_day:
                add(by_day[day].setdefault(acc, {}), toks)
            if C is not None:
                add(C['all'], toks)
                if day in week:
                    add(C['week'], toks)
        if C is not None and not rec.get('sub'):
            C['sessions'].add(rec['sid'])
            if rec.get('lines'):
                C['lines'][0] += rec['lines'][0]
                C['lines'][1] += rec['lines'][1]
            if (rec.get('end') or '') > C['last']:
                C['last'] = rec.get('end') or ''

    def tok(t):
        return sum(sum(v) for v in t.values())

    def money(t):
        v = usd(t, table)
        return None if v is None else round(v, 2)

    out_cards = sorted(({'card': n, 'usd': money(c['all']), 'tokens': tok(c['all']), 'usd_week': money(c['week']),
                         'sessions': len(c['sessions']), 'lines_added': c['lines'][0], 'lines_removed': c['lines'][1],
                         'last': c['last'] or None} for n, c in cards.items()),
                       key=lambda c: -(c['usd'] or c['tokens']))
    unassigned = {}
    for rec in idx['files'].values():
        if rec.get('card') is None:
            for toks in (rec.get('days') or {}).values():
                add(unassigned, toks)
    return {
        'accounts': {a: {'usd_today': money(v['today']), 'usd_week': money(v['week']), 'usd_all': money(v['all']),
                         'tokens_week': tok(v['week'])} for a, v in accounts.items() if a},
        'cards': out_cards,
        'days': [{'day': d, 'usd': {a: money(t) for a, t in by_day[d].items()}} for d in window],
        'no_card_usd': money(unassigned),
        'files': len(idx['files']),
    }


def scan_now():
    """One refresh (the background thread and the CLI). Never two at once."""
    if not LOCK.acquire(blocking=False):
        return
    try:
        _state['scanning'] = True
        t = time.time()
        p = prices()
        idx = refresh(_state['index'] or load_index(), fam_fn=p[1] if p else None)
        save_index(idx)
        _state.update(index=idx, scanned_at=datetime.now().astimezone().isoformat(timespec='seconds'), error=None,
                      took_s=round(time.time() - t, 1))
    except Exception as e:  # noqa: BLE001 - the page says it; the next round tries again
        _state['error'] = f'{type(e).__name__}: {e}'
    finally:
        _state['scanning'] = False
        LOCK.release()


def start_background(every_s: int = 120):
    """The server calls this once: a scan now, then one every `every_s` seconds (only new bytes are read)."""
    def loop():
        while True:
            scan_now()
            time.sleep(every_s)
    threading.Thread(target=loop, name='costs', daemon=True).start()


def api() -> dict:
    """GET /api/costs. While the first scan runs: {scanning: true} and no numbers yet."""
    p = prices()
    base = {'scanning': _state['scanning'], 'scanned_at': _state['scanned_at'], 'error': _state['error'],
            'took_s': _state['took_s'], 'prices_from': (p[2] if p else None),
            'note': 'API-equivalent estimate from token counts (token_spend.py prices), not what a plan costs'}
    idx = _state['index']
    if idx is None:
        return base
    return {**base, **summary(idx, p[0] if p else None)}


def main(argv):
    scan_now()
    a = api()
    if '-json' in [x.lower() for x in argv]:
        print(json.dumps(a, indent=1))
        return 0
    print(f"scanned {a.get('files')} files in {a.get('took_s')} s; prices {a.get('prices_from')}; error {a.get('error')}")
    for k, v in (a.get('accounts') or {}).items():
        print(f"  {k:10} today ${v['usd_today']}  7 days ${v['usd_week']}  all ${v['usd_all']}")
    print('  no card: $', a.get('no_card_usd'))
    for c in (a.get('cards') or [])[:15]:
        print(f"  TASK-{c['card']:<5} ${c['usd']:<9} 7d ${c['usd_week']:<8} {c['sessions']} sessions  +{c['lines_added']}/-{c['lines_removed']}")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
