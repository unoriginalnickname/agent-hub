"""sessions.py: agents started from a card, who is on which card, and handoffs (hub redesign, owner 3 Dec 2026: ideas 2, 4
and 5 of "make us both effective").

  Work on this / Review with an agent   POST /api/launch {card, kind: work|review, message?, ...}: the first message is
                                        drafted here (GET /api/launch?card=N&kind=work shows it; the owner may edit it)
  Who is on which card                  every launch with a card is a line in launch.log ({card, kind, account, tab});
                                        sessions() joins them with the live tabs of "Agent terminals"
  Handoffs                              a session that stops before the card is done writes one (POST /api/handoff, or
                                        py -3 sessions.py -Handoff -Card N -File notes.md); Continue in a new agent =
                                        POST /api/launch {handoff: id}, which starts from it

Handoffs are files in handoffs/ next to this file: <yyyymmdd-hhmmss>-task-<n>.md (or -none.md), first lines
"card: N", "account: x", "at: ...", a blank line, then the text. The hub never deletes one.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HANDOFFS = HERE / 'handoffs'
LOG = HERE / 'launch.log'
HUB_URL = 'http://127.0.0.1:8765'
KINDS = ('work', 'review', 'continue')
MAX_MESSAGE = 8000          # the message rides on the pwsh command line (32767 chars in all)
MAX_HANDOFF = 100_000
HANDOFF_ID = re.compile(r'^\d{8}-\d{6}(-\d+)?-(task-\d+|none)$')


class SessionError(ValueError):
    """A bad card, handoff or message: the caller's mistake."""


def card_of(n) -> dict:
    """The live or archived card TASK-n (backlog.py's fields, with 'file'); SessionError when there is none."""
    import backlog
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise SessionError(f'card must be a number, not {n!r}') from None
    c = next((c for c in backlog.cards() if c['n'] == n), None)
    if c is None:
        raise SessionError(f'no card TASK-{n}')
    return c


def handoff_help(n: int | None) -> str:
    card = f' -Card {n}' if n is not None else ''
    return (f'If you stop before the work is done, leave a handoff for the next agent: write your notes (what is done, '
            f'what is next, what is open) to a file and run py -3 {(HERE / "sessions.py").as_posix()} -Handoff{card} '
            f'-File <that file>.')


def first_message(kind: str, card: dict | None = None, handoff: dict | None = None) -> str:
    """The message a session starts with. kind: work (do the card), review (check an Awaiting Review card), continue
    (start from a handoff, with or without a card)."""
    if kind not in KINDS:
        raise SessionError(f'kind must be one of {", ".join(KINDS)}')
    n = card['n'] if card else (handoff or {}).get('card')
    head = f"TASK-{card['n']} {card['title']} (status {card['status']}). The card: {card['file']}" if card else ''
    if kind == 'continue':
        if not handoff:
            raise SessionError('continue needs a handoff')
        return (f"Continue from the handoff at {handoff['path']} (written {handoff['at']}"
                f"{', by ' + handoff['account'] if handoff.get('account') else ''}). Read it first, then the card"
                f"{': ' + head if head else ''}. Carry on where it stops. " + handoff_help(n))
    if not card:
        raise SessionError(f'{kind} needs a card')
    if kind == 'review':   # fallout TASK-715: the note it ends with drives the review pipeline (PLAN REVIEW C3)
        return (f"Review {head}. Read the card and the worker's SELF-REVIEW note, then check every acceptance check "
                f"against the code and its tests: run the tests, read the change (doc-3, skill review-card). List the "
                f"rules the change adds (limits, a missing card or missing data, two at once, the choice between "
                f"options), test each at its edges and write a line RULES CHECKED: <rule and edge: result; ...> (or "
                f"none, as for a docs-only change). Reproduce each finding before you report it and give it a line "
                f"REPRODUCED: <how> (the probe, command or test and what it showed; for a text finding the file:line); "
                f"one you cannot reproduce you drop or mark UNPROVEN, and UNPROVEN findings never alone make VERDICT: "
                f"FIX. Do not build the fixes. Then do a "
                f"second pass over your own findings: drop what does not hold, add what you missed. Write ONE note "
                f"with backlog-note.py, the verdict on a line of its own: VERDICT: MERGE (leave the status Awaiting "
                f"Review and add a line TESTS GREEN: <what ran>, log <path>) or VERDICT: FIX (-Status 'In Progress' "
                f"and a Next: line with the fixes, or a LEFT: line saying what is left and why). Anything only the "
                f"owner can judge (a feel check, a CE behaviour change) goes on a line OWNER CHECK: <what>. Do not "
                f"merge and do not start agents: the review pipeline (fallout tools\\review_pipeline.py) reads your "
                f"note and merges at once under THE merge rule (owner 6 Dec 2026) or starts a fix agent.")
    return (f"Work on {head}. Read the card first, then work through its unticked acceptance checks in order; tick each "
            f"one on the card when it is done and proven. When all are done, check your work against doc-3 and hand "
            f"in with ONE note with backlog-note.py -Status 'Awaiting Review' that has a line SELF-REVIEW: <what you "
            f"checked and found>; a fresh reviewer then starts by itself. " + handoff_help(n))


def clean_message(msg) -> str:
    """The owner's (edited) message as one claude argument: text, not empty, not too long, never read as an option."""
    if not isinstance(msg, str) or not msg.strip():
        raise SessionError('the first message is empty')
    msg = msg.strip()
    if len(msg) > MAX_MESSAGE:
        raise SessionError(f'the first message is {len(msg)} characters; at most {MAX_MESSAGE}')
    return ' ' + msg if msg.startswith('-') else msg   # a leading space: claude reads it as the prompt, not an option


# ------------------------------------------------------------------------------------------------------------ handoffs
def parse_handoff(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None
    head, _, body = text.partition('\n\n')
    meta = dict(line.split(': ', 1) for line in head.splitlines() if ': ' in line)
    card = meta.get('card', '')
    first = next((ln.strip('# ').strip() for ln in body.splitlines() if ln.strip()), '')
    return {'id': path.stem, 'card': int(card) if card.isdigit() else None, 'account': meta.get('account') or None,
            'at': meta.get('at', ''), 'title': first[:160], 'path': str(path), 'text': body}


def handoffs(folder: Path | None = None, log: Path | None = None, card=None, text: bool = False) -> list[dict]:
    """Every handoff, newest first; 'continued' = the launches that started from it ({at, account, tab})."""
    folder = folder or HANDOFFS
    used = {}
    for line in log_lines(log):
        if line.get('handoff'):
            used.setdefault(line['handoff'], []).append({k: line.get(k) for k in ('at', 'account', 'tab')})
    out = []
    for p in sorted(folder.glob('*.md'), reverse=True) if folder.is_dir() else []:
        h = parse_handoff(p)
        if h is None or (card is not None and h['card'] != int(card)):
            continue
        h['continued'] = used.get(h['id'], [])
        if not text:
            h.pop('text')
        out.append(h)
    return out


def get_handoff(hid: str, folder: Path | None = None) -> dict:
    if not isinstance(hid, str) or not HANDOFF_ID.match(hid):
        raise SessionError(f'no handoff {hid!r}')
    h = parse_handoff((folder or HANDOFFS) / f'{hid}.md')
    if h is None:
        raise SessionError(f'no handoff {hid!r}')
    return h


def write_handoff(req: dict, folder: Path | None = None) -> dict:
    """{text, card?, account?} -> a new file in handoffs/ (never overwrites one). The handoff, without its text."""
    folder = folder or HANDOFFS
    txt = req.get('text')
    if not isinstance(txt, str) or not txt.strip():
        raise SessionError('a handoff needs text')
    if len(txt) > MAX_HANDOFF:
        raise SessionError(f'a handoff is at most {MAX_HANDOFF} characters')
    n = None
    if req.get('card') not in (None, ''):
        n = card_of(req['card'])['n']
    acc = str(req.get('account') or '').strip()
    if not re.fullmatch(r'[\w .@-]{0,80}', acc):
        raise SessionError('account: letters, digits, space . @ - only')
    folder.mkdir(parents=True, exist_ok=True)
    stamp, tail = time.strftime('%Y%m%d-%H%M%S'), f'task-{n}' if n is not None else 'none'
    for i in range(100):
        p = folder / (f'{stamp}-{tail}.md' if i == 0 else f'{stamp}-{i}-{tail}.md')
        try:
            with open(p, 'x', encoding='utf-8', newline='\n') as f:
                f.write(f"card: {n if n is not None else ''}\naccount: {acc}\nat: {time.strftime('%Y-%m-%d %H:%M')}"
                        f"\n\n{txt.strip()}\n")
            break
        except FileExistsError:
            continue
    else:
        raise SessionError('too many handoffs this second')
    h = parse_handoff(p)
    h.pop('text')
    return h | {'continued': []}


# ------------------------------------------------------------------------------------------------------------ sessions
def log_lines(log: Path | None = None) -> list[dict]:
    try:
        raw = (log or LOG).read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    out = []
    for ln in raw:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def live_tabs() -> dict | None:
    """{tab id: alive} from "Agent terminals", or None when it is not running (then aliveness is unknown)."""
    try:
        import launch
        import importlib.util
        spec = importlib.util.spec_from_file_location('agent_term', launch.AGENT_TERM)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not mod.running():
            return None
        return {str(t['id']): bool(t.get('alive')) for t in mod._call('/api/tabs', timeout=2)}
    except Exception:   # noqa: BLE001  a broken or missing agent_term must not break the hub
        return None


def sessions(log: Path | None = None, tabs: dict | None = None, labels: dict | None = None) -> list[dict]:
    """Every launch that carried a card or a handoff, newest first: {card, kind, account, label, at, tab, alive,
    handoff}. alive: True/False from the live tabs, None when unknown; a tab no longer listed has ended."""
    out = []
    for d in log_lines(log):
        if d.get('card') is None and not d.get('handoff'):
            continue
        if not d.get('tab'):
            continue
        tab = str(d['tab'])
        alive = None if tabs is None else tabs.get(tab, False)
        out.append({'card': d.get('card'), 'kind': d.get('kind'), 'account': d.get('account'),
                    'label': (labels or {}).get(d.get('account')) or d.get('account'), 'at': d.get('at'), 'tab': tab,
                    'alive': alive, 'handoff': d.get('handoff')})
    out.reverse()
    return out


def on_card(sess: list[dict]) -> dict:
    """{card: [sessions still running or of unknown state, newest first]}: what a card shows as "Account 3, started
    16:20"."""
    out = {}
    for s in sess:
        if s['card'] is not None and s['alive'] is not False:
            out.setdefault(str(s['card']), []).append(s)
    return out


def main(argv):
    it, a = iter(argv), {}
    for x in it:
        k = x.lower().lstrip('-')
        a[k] = next(it, None) if k in ('card', 'file', 'account') else True
    if a.get('handoff'):
        if not a.get('file'):
            print('give -File <notes file>')
            return 2
        try:
            h = write_handoff({'text': Path(a['file']).read_text(encoding='utf-8'), 'card': a.get('card'),
                               'account': a.get('account') or ''})
        except (OSError, UnicodeDecodeError, SessionError) as e:
            print(f'FAIL: {e}')
            return 1
        print(f"handoff {h['id']} written: {h['path']}")
        return 0
    if a.get('list') or not a:
        print(json.dumps({'sessions': sessions(tabs=live_tabs()), 'handoffs': handoffs()}, indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
