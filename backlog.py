"""backlog.py: the Fallout backlog as data for the hub (GET /api/backlog, and the Needs you strip in /api/state).

Reads the card files only (never writes): <backlog>/tasks/*.md are live cards, <backlog>/archive/**/*.md are archived
(closed whatever their status says). A card is open when it is live and its status is not Done.
'Closed at' is the card's updated_date (the files keep no separate close date).

  py -3 backlog.py            print the summary as JSON
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BACKLOG = Path('F:/development/fallout/backlog')
CLOSED = 'Done'
WAITING_ON_OWNER = ('Awaiting Review', 'Blocked')    # a review to give or a block to lift: the owner's move
READY = ('Planned', 'Queue')                         # ready to work on when every dependency is Done
OPEN_DAYS = 29                                       # the open-cards line covers this many days
TREND_DAYS = 12
ID = re.compile(r'^TASK-(\d+)$', re.I)
AC = re.compile(r'^- \[( |x|X)\] ', re.M)


def scalar(v: str):
    v = v.strip()
    if v == '[]':
        return []
    if v.startswith('[') and v.endswith(']'):
        return [scalar(x) for x in v[1:-1].split(',') if x.strip()]
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1].replace('\\"', '"')
    return v


def front(text: str) -> tuple[dict, str]:
    """'---' YAML front matter (the subset the cards use: 'key: value', 'key: []', a block list of '  - item') and
    the body after it. ({}, text) when there is none."""
    text = text.lstrip('\ufeff')
    if not text.startswith('---'):
        return {}, text
    end = text.find('\n---', 3)
    if end < 0:
        return {}, text
    meta, key, fold = {}, None, None
    for line in text[3:end].splitlines():
        if not line.strip():
            continue
        m = re.match(r'^([A-Za-z_][\w-]*):(.*)$', line)
        if m:
            key, v = m.group(1), m.group(2).strip()
            fold = v[0] if v[:1] in ('>', '|') else None     # '>-' / '|' block scalar: the indented lines below
            meta[key] = '' if fold else scalar(v) if v else []
        elif key and fold:
            meta[key] = (meta[key] + ('\n' if fold == '|' else ' ') if meta[key] else '') + line.strip()
        elif key and line.lstrip().startswith('- '):
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(scalar(line.lstrip()[2:]))
    return meta, text[end + 4:].lstrip('-').lstrip('\n')


def day_of(v) -> str | None:
    """'2026-11-05T13:24:00Z' / '2026-11-05 13:24' -> '2026-11-05'; None when it is no date."""
    m = re.match(r'^(\d{4}-\d{2}-\d{2})', str(v or ''))
    return m.group(1) if m else None


def card(path: Path, archived: bool) -> dict | None:
    try:
        meta, body = front(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError):
        return None
    m = ID.match(str(meta.get('id') or ''))
    if not m:
        return None
    ac = AC.findall(body.split('<!-- AC:END -->')[0].split('<!-- AC:BEGIN -->')[-1]) if '<!-- AC:BEGIN -->' in body else []
    status = str(meta.get('status') or '')
    lst = lambda k: [str(x) for x in meta.get(k) or []] if isinstance(meta.get(k), list) else [str(meta[k])] if meta.get(k) else []
    return {'n': int(m.group(1)), 'id': f'TASK-{m.group(1)}', 'title': str(meta.get('title') or ''),
            'status': status, 'labels': lst('labels'), 'assignee': lst('assignee'),
            'priority': str(meta.get('priority') or '') or None,
            'deps': [int(d.split('-')[-1]) for d in lst('dependencies') if re.fullmatch(r'(?i)task-\d+', d)],
            'created': day_of(meta.get('created_date')), 'updated': day_of(meta.get('updated_date')),
            'checks': len(ac), 'ticked': sum(x != ' ' for x in ac),
            'archived': archived, 'open': not archived and status != CLOSED, 'file': str(path)}


def cards(root: Path | None = None) -> list[dict]:
    root = root or BACKLOG
    out = [c for p in sorted((root / 'tasks').glob('*.md')) if (c := card(p, False))]
    out += [c for p in sorted((root / 'archive').rglob('*.md')) if (c := card(p, True))]
    return out


def age(c: dict, today: date) -> int | None:
    return (today - date.fromisoformat(c['created'])).days if c['created'] else None


def short(c: dict, today: date) -> dict:
    return {k: c[k] for k in ('n', 'id', 'title', 'status', 'labels', 'priority', 'checks', 'ticked', 'updated')} | {
        'age': age(c, today)}


def summary(root: Path | None = None, today: date | None = None) -> dict:
    """The Backlog tab: tiles, Waiting on you, Ready to work on, open cards per day (29), created vs closed per day, open by
    status and label, untouched longest. Lists are short card views (the page links to the card by number)."""
    today = today or datetime.now(timezone.utc).astimezone().date()
    all_ = cards(root)
    by_n = {c['n']: c for c in all_}
    open_ = [c for c in all_ if c['open']]
    done = lambda n: n not in by_n or by_n[n]['status'] == CLOSED or by_n[n]['archived']
    waiting = [c for c in open_ if c['status'] in WAITING_ON_OWNER]
    ready = [c for c in open_ if c['status'] in READY and all(done(d) for d in c['deps'])]
    rank = {'p0': 0, 'p1': 1, 'high': 1, 'medium': 2, 'low': 3}
    ready.sort(key=lambda c: (rank.get(c['priority'] or '', 4), c['n']))
    untouched = sorted((c for c in open_ if c['updated'] or c['created']), key=lambda c: c['updated'] or c['created'])
    days = [(today - timedelta(days=i)).isoformat() for i in range(TREND_DAYS - 1, -1, -1)]
    closed = [c for c in all_ if not c['open']]
    # open on day d: created by then, and not closed by then (archived/Done cards closed on their updated day)
    open_days = [{'day': d, 'open': sum(1 for c in all_ if c['created'] and c['created'] <= d
                                        and (c['open'] or (c['updated'] or c['created']) > d))}
                 for d in ((today - timedelta(days=i)).isoformat() for i in range(OPEN_DAYS - 1, -1, -1))]
    trend = [{'day': d, 'created': sum(c['created'] == d for c in all_), 'closed': sum(c['updated'] == d for c in closed)}
             for d in days]
    count = lambda key: sorted(((k, sum(1 for c in open_ for v in (c[key] if key == 'labels' else [c[key]]) if v == k))
                                for k in {v for c in open_ for v in (c[key] if key == 'labels' else [c[key]])}),
                               key=lambda kv: (-kv[1], kv[0]))
    checks = sum(c['checks'] for c in open_)
    return {
        'root': str(root or BACKLOG), 'today': today.isoformat(),
        'tiles': {'cards': len(all_), 'open': len(open_), 'awaiting_review': sum(c['status'] == 'Awaiting Review' for c in open_),
                  'blocked': sum(c['status'] == 'Blocked' for c in open_),
                  'in_progress': sum(c['status'] == 'In Progress' for c in open_),
                  'on_hold': sum(c['status'] == 'On Hold' for c in open_),
                  'checks_ticked_pct': round(100 * sum(c['ticked'] for c in open_) / checks) if checks else None},
        'waiting_on_you': [short(c, today) for c in sorted(waiting, key=lambda c: (c['status'], c['n']))],
        'ready': [short(c, today) for c in ready],
        'in_progress': [short(c, today) for c in open_ if c['status'] == 'In Progress'],
        'open_by_day': open_days,
        'trend': trend,
        'by_status': [{'status': k, 'n': n} for k, n in count('status')],
        'by_label': [{'label': k, 'n': n} for k, n in count('labels')],
        'untouched': [short(c, today) for c in untouched[:10]],
        'cards': [{'n': c['n'], 'status': c['status'], 'open': c['open'], 'archived': c['archived'], 'waiting': c['status'] in WAITING_ON_OWNER
                   and c['open'], 'title': c['title'], 'created': c['created'],
                   'closed': None if c['open'] else c['updated'], 'checks': c['checks']} for c in all_],
    }


if __name__ == '__main__':
    print(json.dumps(summary(Path(sys.argv[1]) if len(sys.argv) > 1 else None), indent=1))
