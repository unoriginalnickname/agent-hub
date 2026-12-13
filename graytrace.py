"""graytrace.py: the gray-hub trace (TASK-718, owner 6 Dec 2026: "the whole hub page turns gray ... only a reload brings it
back"). One timeline, written without the owner doing anything:
  page    what the hub page last said about itself (app/src/features/trace/trace.ts posts it to POST /api/trace): a beat every 15 s
          (visibility, focus, frames drawn in half a second, size, heap, long tasks, which overlay is open, what is at
          the middle of the window, the WebGL state) and at once on a lifecycle change, a lost WebGL context or an error;
          a new page (a load or the owner's reload) also says how long the page before it had been quiet
  windows display, power, GPU-driver and port-exhaustion events from the System log; Chrome/Edge crash/hang events
  chrome  the Chrome/Edge processes: a GPU process or browser that restarted, renderers that came or went, and a
          RELAUNCH (a renderer id coming back in a new process: its old process had died and a reload started it again).
          Each browser instance by itself; headless or test-driven browsers are left out
  gray    the gray found by itself: GRAY? when a hub page goes silent without saying goodbye (no pagehide/freeze; dead
          or hung, so the screen shows no hub from its last word on), and GRAY? NEW PAGE when the reload that brought it
          back comes; withdrawn when the page speaks again or Chrome says it had discarded it. A watch page (?watch=1,
          or driven by a test) is never judged. Optional: GRAY NOW from the owner's one click on "Gray now.cmd"
          (outside the hub, since a gray hub has no chat to type in)
The server calls start() once; the page lines need start() too (tests set ON and LOG themselves).

  py -3 F:/development/hub/graytrace.py                   the last 40 lines
  py -3 F:/development/hub/graytrace.py -Gray             every gray not withdrawn, with the Chrome/Windows lines near it
  py -3 F:/development/hub/graytrace.py -Mark             a GRAY NOW line now (what "Gray now.cmd" runs)
  py -3 F:/development/hub/graytrace.py -At "2026-12-07 14:05" [-Minutes 5]   everything around a "gray now" time

The log is cache/trace/hub-trace.log; past MAX_BYTES it becomes hub-trace.1.log (one older copy), so the two files
never pass 2 x MAX_BYTES. A log held open by a reader cannot be renamed: it grows until released, at most to
2 x MAX_BYTES. A log that cannot be written loses its line and nothing else.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import onpath

HERE = Path(__file__).resolve().parent
LOG = HERE / 'cache' / 'trace' / 'hub-trace.log'
MAX_BYTES = 3_000_000
EVERY_S = 60             # the Windows / process check
SIZES_EVERY = 10         # every 10th check (10 min) the renderers' memory: a hub renderer growing toward its death
BEAT_S = 15              # the page's beat (app/src/features/trace/trace.ts BEAT_MS); a quiet visible page past 3 beats is a GAP
ON = False               # page lines are written only once start() ran (the real server) or a test set it
_lock = threading.Lock()
_pages: dict[str, dict] = {}     # page id -> {at, last}: the newest few pages
_wake = threading.Event()
KEY = re.compile(r'^[a-z][a-z0-9_]{0,15}$')
SYSTEM = ('Kernel-Power|Power-Troubleshooter|^Display$|nvlddmkm|amdkmdag|amdwddmg|DxgKrnl|Dwm|Tcpip|'
          'Resource-Exhaustion|Kernel-PnP')
APP = 'Application Error|Application Hang|Windows Error Reporting'
# Kernel-PnP and Tcpip say much that is not ours: only these ids (device arrival/removal, port exhaustion) count
IDS = {'Microsoft-Windows-Kernel-PnP': {400, 410, 420, 430}, 'Tcpip': {4231, 4266}}
PS = r'''
$since = (Get-Date).AddSeconds(-SINCE)
$ev = @(Get-WinEvent -FilterHashtable @{LogName='System','Application'; StartTime=$since} -ErrorAction SilentlyContinue |
  Where-Object { ($_.LogName -eq 'System' -and $_.ProviderName -match 'SYSPROV') -or
                 ($_.LogName -eq 'Application' -and $_.ProviderName -match 'APPPROV' -and "$($_.Message)" -match 'chrome|msedge') } |
  ForEach-Object { @{r=$_.RecordId; l=$_.LogName; t=$_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss'); p=$_.ProviderName; i=$_.Id; m=("$($_.Message)" -replace '\s+',' ').Trim()} })
$pr = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe' OR Name='msedge.exe'" | ForEach-Object {
  $c = "$($_.CommandLine)"; $t = if ($c -match '--type=([\w-]+)') { $matches[1] } else { 'browser' }
  $rc = if ($c -match '--renderer-client-id=(\d+)') { [int]$matches[1] } else { 0 }
  @{pid=$_.ProcessId; pp=$_.ParentProcessId; auto=($c -match '--headless|--enable-automation|--remote-debugging-pipe'); b=$_.Name -replace '\.exe$',''; type=$t; rc=$rc; ext=($c -match '--extension-process'); made=$_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss'); mb=[math]::Round($_.WorkingSetSize/1MB)} })
@{ev=$ev; pr=$pr} | ConvertTo-Json -Compress -Depth 3
'''


def _now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def write(kind: str, text: str) -> None:
    """One line `<date time> <kind> <text>`; past MAX_BYTES the log becomes hub-trace.1.log first. A file that cannot be
    renamed or written never raises here: the trace never breaks the hub."""
    line = f'{_now()} {kind:<7} {text}'.replace('\n', ' ')[:2000] + '\n'
    with _lock:
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            size = LOG.stat().st_size if LOG.exists() else 0
            if size + len(line) > MAX_BYTES:
                try:
                    os.replace(LOG, LOG.with_name(LOG.stem + '.1' + LOG.suffix))
                except OSError:             # held open (Windows cannot rename it then): the next line tries again
                    if size + len(line) > 2 * MAX_BYTES:
                        return
            with LOG.open('a', encoding='utf-8') as f:
                f.write(line)
        except OSError:
            pass                            # this line is lost, nothing else


def _val(v) -> str:
    if isinstance(v, bool):
        return '1' if v else '0'
    if isinstance(v, float):
        v = round(v, 2)
    s = str(v).replace(' ', '_') if not isinstance(v, str) else v
    return re.sub(r'\s+', '_', s)[:160]


def page(req: dict) -> dict:
    """POST /api/trace from the hub page: one line, keys and values cut to size (the body itself is capped by the
    server). A new page id with k=load also says when the page before it was last heard, and wakes the process check
    (a reload after a dead renderer shows as a RELAUNCH right beside it). A watch page (a test or a screenshot) is
    written but never judged and never counts as the page before."""
    if not ON:
        return {'ok': True, 'off': True}
    pid = _val(req.get('p', '?'))[:12]
    kind = _val(req.get('k', 'beat'))[:8]
    parts = [f'p={pid}', f'k={kind}']
    for k, v in list(req.items())[:40]:
        if k in ('p', 'k') or not KEY.match(str(k)) or isinstance(v, (dict, list)) or v is None:
            continue
        parts.append(f'{k}={_val(v)}')
    now = time.time()
    ev = req.get('ev')
    with _lock:
        mine = _pages.get(pid)
        watch = bool(mine and mine['watch']) or req.get('watch') in (True, 1, '1', 'true')   # remembered from the load
        before = max((x for x in _pages.items() if x[0] != pid and not x[1]['watch']), key=lambda x: x[1]['at'], default=None)
        flags = []
        if mine and kind == 'beat' and mine['vis'] == 'visible' and now - mine['at'] > 3 * BEAT_S:
            flags.append(f'GAP={round(now - mine["at"])}s')
        if kind == 'beat' and req.get('vis') == 'visible' and req.get('raf') == 0:
            flags.append('NO-FRAMES')
        # 'gone' = the page said goodbye itself (closed, navigated away, frozen by the browser): its silence is no gray
        gone = (kind == 'ev' and ev in ('pagehide', 'freeze')) or (bool(mine and mine['gone']) and ev not in ('pageshow', 'resume'))
        _pages[pid] = {'at': now, 'vis': req.get('vis', mine['vis'] if mine else '?'), 'last': ' '.join(parts[2:])[:300],
                       'gone': gone, 'silent': False, 'watch': watch}
        for w in (False, True):   # the newest 6 of each: a run of test pages never pushes the owner's dead page out
            for old in sorted((x for x in _pages if _pages[x]['watch'] == w), key=lambda x: _pages[x]['at'])[:-6]:
                del _pages[old]
    write('page', ' '.join(parts + flags))
    if mine and mine['silent']:
        write('gray', f'p={pid} heard again after {round(now - mine["at"])} s silent: the page was not dead (a hang, the PC '
                      f'asleep or a throttled tab), so the GRAY? line before is withdrawn')
    if kind == 'load' and not mine and before and not watch:
        bid, b = before
        quiet = now - b['at']
        # Chrome's Memory Saver discards a hidden tab without a goodbye and reloads it when shown (document.wasDiscarded)
        disc = req.get('disc') in (True, 1, '1', 'true')
        gray = not b['gone'] and not disc and (b['silent'] or quiet > _limit(b))
        if disc and b['silent']:
            write('gray', f'p={bid} was discarded by Chrome (Memory Saver), not dead: its GRAY? line is withdrawn')
        if gray:
            b['silent'] = True      # said here: if it speaks after all, that withdraws this line too
        write('gray' if gray else 'page',
              f'p={pid} {"GRAY? " if gray else ""}NEW PAGE ({_val(req.get("nav", "?"))}); the page before, p={bid}, was '
              f'last heard {datetime.fromtimestamp(b["at"]):%H:%M:%S} ({round(quiet)} s before'
              f'{", without saying goodbye: it died or hung, and this reload brought the hub back" if gray else ""}): {b["last"]}')
        _wake.set()
    return {'ok': True}


SILENT_VISIBLE_S = 4 * BEAT_S    # a shown page beats every 15 s
SILENT_HIDDEN_S = 330            # a hidden tab's timers may run only once a minute (Chrome's throttling), and late


def _limit(p: dict) -> float:
    return SILENT_VISIBLE_S if p['vis'] == 'visible' else SILENT_HIDDEN_S


def silent_check(now: float | None = None) -> list[str]:
    """The gray found without anyone reporting it (orchestrator 6 Dec 2026: the owner is never asked): a page that went
    quiet without saying goodbye (no pagehide/freeze) is dead or hung, and the screen shows no hub from about the
    time it was last heard. One GRAY? line per page, written by the watch loop (so at most EVERY_S late); the time
    in it is the page's last word, i.e. when the gray began."""
    now = time.time() if now is None else now
    out = []
    with _lock:
        for pid, p in _pages.items():
            if p['gone'] or p['silent'] or p['watch'] or now - p['at'] <= _limit(p):
                continue
            p['silent'] = True
            out.append(f'p={pid} GRAY? the {p["vis"]} hub page went silent at {datetime.fromtimestamp(p["at"]):%H:%M:%S} '
                       f'without saying goodbye ({round(now - p["at"])} s ago): it died or hung. Its last word: {p["last"]}')
    for line in out:
        write('gray', line)
    return out


# ---- Windows events and browser processes -----------------------------------------------------------------------

def _browser(p: dict) -> int:
    """The browser instance a process belongs to: itself, or the parent that started it."""
    return p['pid'] if p['type'] == 'browser' else p.get('pp', 0)


class Procs:
    """Remembers the browser processes between checks and says what changed, each browser instance by itself (renderer
    ids start again in every browser). Headless and test-driven browsers are left out with all their processes."""

    def __init__(self):
        self.seen: dict[int, dict] = {}
        self.by_rc: dict[tuple, int] = {}    # (browser pid, renderer id) -> its newest process
        self.gpu: dict[int, int] = {}        # browser pid -> its GPU process
        self.first = True

    def check(self, procs: list[dict]) -> list[str]:
        every = {p['pid']: p for p in procs if isinstance(p, dict) and 'pid' in p}
        mains = {pid: p for pid, p in every.items() if p['type'] == 'browser' and not p.get('auto')}
        now = {pid: p for pid, p in every.items() if _browser(p) in mains}
        out = []
        if self.first:
            self.first = False
            for main in sorted(mains.values(), key=lambda p: (p['b'], p['made'])):
                mine = [p for p in now.values() if _browser(p) == main['pid']]
                gpu = [p['pid'] for p in mine if p['type'] == 'gpu-process']
                ren = sorted((p for p in mine if p['type'] == 'renderer'), key=lambda p: p['made'])
                line = (f"watching {main['b']}: browser {main['pid']} (since {main['made']}), gpu {gpu or '-'}, "
                        f'{len(ren)} renderers')
                # a renderer id lower than one made before it = an old renderer slot started again (a reload after
                # its process died); seen once at the start, later RELAUNCH says it as it happens
                late = [p for i, p in enumerate(ren) if any(q['rc'] > p['rc'] for q in ren[:i])]
                if late:
                    line += '; relaunched before the watch: ' + ', '.join(f"rc={p['rc']} pid={p['pid']} at {p['made']}" for p in late)
                out.append(line)
        else:
            for pid, p in now.items():
                if pid in self.seen:
                    continue
                if p['type'] == 'renderer' and p['rc']:
                    old = self.by_rc.get((_browser(p), p['rc']))
                    if old and old != pid and old not in now:
                        out.append(f"RELAUNCH {p['b']} rc={p['rc']} pid {old} -> {pid} made {p['made']}"
                                   f"{' (extension)' if p['ext'] else ''}: its old process had died")
                        continue
                    out.append(f"new {p['b']} renderer rc={p['rc']} pid={pid} made {p['made']}{' (extension)' if p['ext'] else ''}")
                elif p['type'] == 'browser':
                    # 'old -> new' only for a browser that is gone; one that still runs was not replaced
                    was = [q['pid'] for q in self.seen.values()
                           if q['type'] == 'browser' and q['b'] == p['b'] and q['pid'] not in now]
                    out.append(f"BROWSER-START {p['b']} pid {was[0] if was else '-'} -> {pid} made {p['made']}")
            for pid, p in self.seen.items():
                if pid not in now and p['type'] in ('renderer', 'gpu-process', 'browser'):
                    out.append(f"gone {p['b']} {p['type']} rc={p['rc']} pid={pid} (made {p['made']}, {p['mb']} MB)")
        # a GPU restart = this browser's remembered GPU process is gone and it has another (even a check or more later)
        for home, main in mains.items():
            gpus = [p for p in now.values() if p['type'] == 'gpu-process' and _browser(p) == home]
            old = self.gpu.get(home)
            if gpus and old not in [p['pid'] for p in gpus]:
                if old:
                    out.append(f"GPU-RESTART {main['b']} pid {old} -> {gpus[0]['pid']} made {gpus[0]['made']}")
                self.gpu[home] = gpus[0]['pid']
        self.seen = now
        for pid, p in now.items():
            if p['type'] == 'renderer' and p['rc']:
                self.by_rc[(_browser(p), p['rc'])] = pid
        self.by_rc = {k: v for k, v in self.by_rc.items() if k[0] in mains}     # a closed browser is forgotten
        self.gpu = {k: v for k, v in self.gpu.items() if k in mains}
        return out

    def sizes(self, top: int = 3) -> list[str]:
        """One line per watched browser: its renderers' memory and the biggest ones (10 Dec 2026: the hub's renderer
        was seen only at its death, 1194 MB; this shows it growing before)."""
        out = []
        for home in sorted({_browser(p) for p in self.seen.values()}):
            main = self.seen.get(home)
            ren = sorted((p for p in self.seen.values() if p['type'] == 'renderer' and _browser(p) == home),
                         key=lambda p: -p['mb'])
            if not main or not ren:
                continue
            big = ', '.join(f"rc={p['rc']} pid={p['pid']} {round(p['mb'])} MB (since {p['made']}"
                            f"{', extension' if p['ext'] else ''})" for p in ren[:top])
            out.append(f"sizes {main['b']}: {len(ren)} renderers {round(sum(p['mb'] for p in ren))} MB; biggest {big}")
        return out


def poll(since_s: int) -> dict:
    """One PowerShell run: the System/Application events of the last since_s seconds and the browser processes."""
    script = PS.replace('SINCE', str(int(since_s))).replace('SYSPROV', SYSTEM).replace('APPPROV', APP)
    r = subprocess.run([onpath.program('pwsh'), '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, text=True,
                       timeout=90, creationflags=0x08000000 | 0x00004000)   # no window, below-normal priority
    d = json.loads(r.stdout.strip() or '{}')
    for k in ('ev', 'pr'):
        if isinstance(d.get(k), dict):
            d[k] = [d[k]]
        d[k] = d.get(k) or []
    return d


def events(evs: list[dict], seen: set) -> list[str]:
    out = []
    for e in sorted(evs, key=lambda e: (e.get('t', ''), e.get('r', 0))):
        key = (e.get('l'), e.get('r'))
        if key in seen:
            continue
        seen.add(key)
        ids = IDS.get(e.get('p'))
        if ids and e.get('i') not in ids:
            continue
        out.append(f"{e.get('t')} {e.get('l')} {e.get('p')}/{e.get('i')} {str(e.get('m') or '')[:200]}")
    return out


def watch_loop():
    procs, seen, last, n = Procs(), set(), time.time() - 30, 0
    while True:
        started = time.time()
        try:
            d = poll(started - last + 10)
            for line in events(d['ev'], seen):
                write('windows', line)
            for line in procs.check(d['pr']):
                write('chrome', line)
            n += 1
            if n % SIZES_EVERY == 1:
                for line in procs.sizes():
                    write('chrome', line)
            silent_check()
            last = started
            if len(seen) > 5000:
                seen.clear()
        except Exception as e:   # noqa: BLE001 - the watch must never stop the hub; it says why and tries again
            with contextlib.suppress(Exception):    # the write itself may be what failed: the thread goes on
                write('trace', f'the Windows/process check failed: {type(e).__name__}: {str(e)[:200]}')
        _wake.wait(EVERY_S)
        _wake.clear()


def start() -> None:
    """The real server calls this once: page lines on, the Windows/process watch in the background."""
    global ON
    ON = True
    write('trace', f'hub server started (pid {os.getpid()}); page beat {BEAT_S} s, Windows/process check {EVERY_S} s')
    threading.Thread(target=watch_loop, name='trace', daemon=True).start()


def around(at: str, minutes: float) -> list[str]:
    t = datetime.strptime(at, '%Y-%m-%d %H:%M')
    lo, hi = t - timedelta(minutes=minutes), t + timedelta(minutes=minutes)
    out = []
    for f in (LOG.with_name(LOG.stem + '.1' + LOG.suffix), LOG):
        if f.is_file():
            for line in f.read_text(encoding='utf-8', errors='replace').splitlines():
                try:
                    when = datetime.strptime(line[:19], '%Y-%m-%d %H:%M:%S')
                except ValueError:
                    continue
                if lo <= when <= hi:
                    out.append(line)
    return out


NEAR = re.compile(r' (chrome|windows) | (NO-FRAMES|GAP=|ev=webgl-lost|ev=crash|ev=error)')


# the lines that take a GRAY? back; the page a gray line is about; how long before the line that page was last heard
WITHDRAWN = re.compile(r'^p=(\S+) (?:heard again after|was discarded by Chrome)')
ABOUT = (re.compile(r'; the page before, p=([^,\s]+),'), re.compile(r'^p=(\S+) GRAY\?'))
QUIET = re.compile(r'without saying goodbye \((\d+) s ago\)|was last heard \d\d:\d\d:\d\d \((\d+) s before')


def grays(window_s: int = 180) -> list[list[str]]:
    """Every gray not withdrawn, each with the Chrome / Windows / warning lines from window_s seconds before the page
    was last heard (a hidden page is judged minutes later) to window_s seconds after the gray line."""
    rows = []
    for f in (LOG.with_name(LOG.stem + '.1' + LOG.suffix), LOG):
        if f.is_file():
            for line in f.read_text(encoding='utf-8', errors='replace').splitlines():
                try:
                    rows.append((datetime.strptime(line[:19], '%Y-%m-%d %H:%M:%S'), line))
                except ValueError:
                    pass
    found = []   # (page id or None, line written, line)
    for when, line in rows:
        if line[20:27].strip() != 'gray':
            continue
        text = line[28:]
        back = WITHDRAWN.match(text)
        if back:
            found = [f for f in found if f[0] != back[1]]
            continue
        about = ABOUT[0].search(text) or ABOUT[1].match(text)
        found.append((about[1] if about else None, when, line))
    out = []
    for _, when, line in found:
        quiet = QUIET.search(line)
        lo = when - timedelta(seconds=window_s + (int(quiet[1] or quiet[2]) if quiet else 0))
        hi = when + timedelta(seconds=window_s)
        out.append([x for t, x in rows if x == line or (lo <= t <= hi and NEAR.search(x))])
    return out


def main(argv: list[str]) -> int:
    if '-h' in argv or '-Help' in argv:
        print(__doc__)
        return 0
    if '-Mark' in argv:  # the owner's one click outside the hub ("Gray now.cmd"): a gray line at this moment
        write('gray', 'GRAY NOW marked by the owner (Gray now.cmd)')
        print(f'marked {_now()} in {LOG}')
        return 0
    if '-Gray' in argv:
        found = grays()
        print('\n\n'.join('\n'.join(g) for g in found) if found else f'no gray found in {LOG}')
        return 0
    if '-At' in argv:
        i = argv.index('-At')
        mins = float(argv[argv.index('-Minutes') + 1]) if '-Minutes' in argv else 5
        lines = around(argv[i + 1], mins)
        print('\n'.join(lines) if lines else f'nothing in {LOG} within {mins} min of {argv[i + 1]}')
        return 0
    if not LOG.is_file():
        print(f'no trace yet: {LOG}')
        return 1
    print('\n'.join(LOG.read_text(encoding='utf-8', errors='replace').splitlines()[-40:]))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
