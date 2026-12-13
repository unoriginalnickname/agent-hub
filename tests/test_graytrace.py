"""TASK-718 gray-hub trace (graytrace.py + app/src/trace.js): one timeline with the page's own state and Windows/Chrome.
Checks, in-process and on a private server (never the live hub; the log goes to a temp folder):
  page lines   POST /api/trace writes one line; bad keys, nested values and long values are dropped or cut; JSON only;
               a body over 4 KB is refused; off (ON=False) writes nothing; a GAP and NO-FRAMES are flagged; a new page
               (load) says when the page before it was last heard
  size limit   past MAX_BYTES the log becomes hub-trace.1.log, so the two files never pass 2 x MAX_BYTES
  processes    Procs: a renderer slot started again in a new process = RELAUNCH, a new GPU process = GPU-RESTART,
               a renderer that came before the watch with a lower id = "relaunched before the watch", gone renderers
  events       Windows events: Tcpip / Kernel-PnP only their own ids, each record once
  the page     the built page (app/dist) in Edge/Chrome: a load line, a beat with frames drawn (raf > 0) and its own
               cost in ms, a lost WebGL context on the backlog's background, a reload = NEW PAGE naming the page before
  review 10 Dec  F1 a second or test browser is no GPU-RESTART / RELAUNCH; F2 -Gray leaves out withdrawn grays; F3 -Gray
               takes the lines from the page's last word on; F4 a watch / driven page is never judged, the goodbye is not
               capped; F5 a log held open breaks nothing; F6 the documented -At call works
  py -3 F:/development/hub/tests/test_graytrace.py [-NoBrowser]
"""
import contextlib
import io
import json
import re
import shlex
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import graytrace  # noqa: E402
import server  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


tmp = Path(tempfile.mkdtemp(prefix='hub-trace-'))
graytrace.LOG = tmp / 'hub-trace.log'


def lines():
    return graytrace.LOG.read_text(encoding='utf-8').splitlines() if graytrace.LOG.is_file() else []


# ---- page lines, straight -------------------------------------------------------------------------------------------
graytrace.ON = False
r = graytrace.page({'p': 'aaa', 'k': 'beat', 'vis': 'visible'})
check('off: no line is written before start()', r.get('off') and not lines(), (r, lines()))
graytrace.ON = True
graytrace.page({'p': 'aaa', 'k': 'load', 'nav': 'navigate', 'w': 1440})
graytrace.page({'p': 'aaa', 'k': 'beat', 'vis': 'visible', 'raf': 31, 'Bad Key': 1, 'nest': {'a': 1}, 'lst': [1],
                'none': None, 'long': 'x' * 500, 'sp': 'a b\nc', 'yes': True, 'f': 1.23456})
last = lines()[-1]
check('a beat line has the page id, kind and its values',
      ' page    p=aaa k=beat ' in last and 'vis=visible' in last and 'raf=31' in last, last)
check('bad keys, nested values and None are dropped', 'Bad' not in last and 'nest' not in last and 'lst' not in last
      and 'none=' not in last, last)
check('values are cut to 160 chars, spaces become _, bools 1/0, floats 2 places',
      'long=' + 'x' * 160 + ' ' in last and 'sp=a_b_c' in last and 'yes=1' in last and 'f=1.23' in last, last)
graytrace.page({'p': 'aaa', 'k': 'beat', 'vis': 'visible', 'raf': 0})
check('a shown page that draws no frames is flagged NO-FRAMES', lines()[-1].endswith('NO-FRAMES'), lines()[-1])
graytrace._pages['aaa']['at'] -= 100
graytrace.page({'p': 'aaa', 'k': 'beat', 'vis': 'visible', 'raf': 30})
check('a visible page quiet for more than 3 beats is flagged GAP', re.search(r'GAP=10\ds$', lines()[-1]), lines()[-1])
graytrace._pages['aaa']['at'] -= 40
graytrace.page({'p': 'bbb', 'k': 'load', 'nav': 'reload'})
new = [x for x in lines() if 'NEW PAGE' in x]
check('a new page says when the page before it was last heard and what it said',
      len(new) == 1 and 'p=bbb NEW PAGE (reload); the page before, p=aaa, was last heard' in new[0]
      and '(40 s before)' in new[0] and 'raf=30' in new[0], new)
check('the new page wakes the Windows/process check at once', graytrace._wake.is_set())
graytrace._wake.clear()
for i in range(10):
    graytrace.page({'p': f'x{i}', 'k': 'beat'})
check('only the newest 6 pages are remembered', len(graytrace._pages) == 6, len(graytrace._pages))

# ---- the gray found by itself (no owner report) ---------------------------------------------------------------------
graytrace._pages.clear()
t = time.time()
graytrace.page({'p': 'vis', 'k': 'beat', 'vis': 'visible', 'raf': 30})
graytrace.page({'p': 'hid', 'k': 'beat', 'vis': 'hidden', 'raf': -1})
graytrace.page({'p': 'bye', 'k': 'beat', 'vis': 'visible', 'raf': 30})
graytrace.page({'p': 'bye', 'k': 'ev', 'ev': 'pagehide', 'vis': 'visible'})
check('no gray while every page is within its time', graytrace.silent_check(t + 50) == [])
out = graytrace.silent_check(t + 70)
check('a visible page silent past 60 s without a goodbye is GRAY?, with the time of its last word',
      len(out) == 1 and out[0].startswith('p=vis GRAY? the visible hub page went silent at ')
      and time.strftime('%H:%M:%S', time.localtime(t))[:5] in out[0] and 'raf=30' in out[0]
      and ' gray    p=vis GRAY?' in lines()[-1], out)
check('a GRAY? is said once per page', graytrace.silent_check(t + 80) == [])
check('a page that said goodbye (pagehide) is never GRAY?; a hidden one gets 330 s',
      graytrace.silent_check(t + 300) == [] and [x[:5] for x in graytrace.silent_check(t + 340)] == ['p=hid'])
graytrace.page({'p': 'vis', 'k': 'beat', 'vis': 'visible', 'raf': 30})
check('a GRAY? page that speaks again withdraws it', 'p=vis heard again after' in lines()[-1] and 'withdrawn' in lines()[-1], lines()[-1])
graytrace._pages.clear()
graytrace.page({'p': 'dead', 'k': 'beat', 'vis': 'visible', 'raf': 30})
graytrace._pages['dead']['at'] -= 200
graytrace.page({'p': 'new1', 'k': 'load', 'nav': 'reload'})
check('the reload after a silent page is GRAY? NEW PAGE (the gray ends here)',
      ' gray    p=new1 GRAY? NEW PAGE (reload); the page before, p=dead' in lines()[-1] and 'without saying goodbye' in lines()[-1],
      lines()[-1])
graytrace._pages.clear()
graytrace.page({'p': 'disc', 'k': 'beat', 'vis': 'hidden', 'raf': -1})
graytrace.silent_check(time.time() + 400)
graytrace.page({'p': 'new2', 'k': 'load', 'nav': 'reload', 'disc': True})
check('a page Chrome discarded (Memory Saver) is not a gray: its GRAY? is withdrawn, the reload is a plain NEW PAGE',
      'p=disc was discarded by Chrome' in lines()[-2] and ' page    p=new2 NEW PAGE' in lines()[-1], lines()[-2:])
graytrace.write('chrome', 'RELAUNCH chrome rc=1 pid 1 -> 2 made x: its old process had died')
graytrace.write('page', 'p=zz k=beat far away')
g = graytrace.grays()
check('-Gray lists each gray with the Chrome lines near it', g and any('RELAUNCH' in x for x in g[-1])
      and not any('far away' in x for x in g[-1]), g[-1:] if g else g)
graytrace._pages.clear()
check('-Mark (Gray now.cmd) writes a GRAY NOW line that -Gray lists',
      graytrace.main(['-Mark']) == 0 and ' gray    GRAY NOW marked by the owner' in lines()[-1]
      and any('GRAY NOW' in x for g in graytrace.grays() for x in g), lines()[-1])
check('Gray now.cmd runs graytrace -Mark', '"%~dp0graytrace.py" -Mark' in (HUB / 'Gray now.cmd').read_text(encoding='utf-8'))

# ---- review F2: -Gray lists no withdrawn gray -----------------------------------------------------------------------
def fresh():
    graytrace.LOG.unlink(missing_ok=True)
    graytrace.LOG.with_name('hub-trace.1.log').unlink(missing_ok=True)
    graytrace._pages.clear()
    graytrace._wake.clear()


def heads():
    """The gray line of each -Gray entry."""
    return [next(x for x in g if ' gray    ' in x) for g in graytrace.grays()]


def beat(pid, vis='visible', **more):
    graytrace.page({'p': pid, 'k': 'beat', 'vis': vis, 'raf': 30, **more})


fresh()
beat('slp')
graytrace.silent_check(time.time() + 7200)      # the PC slept two hours
beat('slp')
check('F2 a PC sleep (GRAY?, then heard again) leaves nothing in -Gray', heads() == [], heads())
fresh()
beat('disc', 'hidden')
graytrace.silent_check(time.time() + 400)
graytrace.page({'p': 'new2', 'k': 'load', 'nav': 'reload', 'disc': True})
check('F2 a tab Chrome discarded leaves nothing in -Gray', heads() == [], heads())
for judged in (True, False):                    # with and without a watch-loop GRAY? before the other page loads
    fresh()
    beat('real')
    graytrace._pages['real']['at'] -= 200
    graytrace.silent_check()                    # a real one that stays
    beat('late')
    graytrace._pages['late']['at'] -= 100
    if judged:
        graytrace.silent_check()
    graytrace.page({'p': 'two', 'k': 'load', 'nav': 'navigate'})
    beat('late')
    h = heads()
    check(f'F2 GRAY? NEW PAGE is dropped once the page before speaks again (watch loop first: {judged}); the real one stays',
          len(h) == 1 and 'p=real GRAY?' in h[0], h)

# ---- review F3: -Gray takes the lines from the page's last word on ----------------------------------------------------
real_now = graytrace._now


def at_ago(seconds, kind, text):
    graytrace._now = lambda: datetime.fromtimestamp(time.time() - seconds).strftime('%Y-%m-%d %H:%M:%S')
    graytrace.write(kind, text)
    graytrace._now = real_now


fresh()
beat('hdn', 'hidden')
graytrace._pages['hdn']['at'] -= 380
at_ago(370, 'chrome', 'gone chrome renderer rc=7 pid=7 DIED')
at_ago(900, 'chrome', 'new chrome renderer rc=3 pid=3 LONG-BEFORE')
graytrace.silent_check()
g = graytrace.grays()
check('F3 a hidden page: -Gray shows the Chrome line of its death, written 370 s before the GRAY? line',
      len(g) == 1 and any('DIED' in x for x in g[0]) and not any('LONG-BEFORE' in x for x in g[0]), g)
fresh()
beat('old')
graytrace._pages['old']['at'] -= 3600
at_ago(3590, 'chrome', 'gone chrome renderer rc=8 pid=8 DIED')
graytrace.page({'p': 'new3', 'k': 'load', 'nav': 'reload'})
graytrace.write('chrome', 'RELAUNCH chrome rc=8 pid 8 -> 9 AFTER')
g = graytrace.grays()
check('F3 a late reload: -Gray shows the lines from the last word on and what the reload\'s own check wrote',
      len(g) == 1 and any('DIED' in x for x in g[0]) and any('AFTER' in x for x in g[0]), g)

# ---- review F4: a watch page (tests, screenshots) is never judged -----------------------------------------------------
fresh()
beat('real')
graytrace._pages['real']['at'] -= 200            # dead, not judged yet
for i in range(10):
    graytrace.page({'p': f'w{i}', 'k': 'load', 'watch': True})
check('F4 ten watch pages do not push the dead real page out before it is judged', 'real' in graytrace._pages,
      list(graytrace._pages))
check('F4 a watch page that loads says nothing about the page before it', not [x for x in lines() if 'NEW PAGE' in x],
      [x for x in lines() if 'NEW PAGE' in x][:2])
beat('w9')                                       # a beat without the flag: remembered from the load
beat('restarted', watch=True)                    # the server never saw its load (restart)
out = graytrace.silent_check(time.time() + 400)
check('F4 only the real page is GRAY?, no watch page', [x.split()[0] for x in out] == ['p=real'], out)
fresh()
graytrace.page({'p': 'w', 'k': 'load', 'watch': True})
graytrace._pages['w']['at'] -= 200
graytrace.page({'p': 'own', 'k': 'load', 'nav': 'navigate'})
check('F4 a silent watch page is not "the page before" of the real one', not [x for x in lines() if 'NEW PAGE' in x],
      [x for x in lines() if 'NEW PAGE' in x])

# ---- review F6: the -At call as the usage line writes it --------------------------------------------------------------
fresh()
graytrace._now = lambda: '2026-12-07 14:06:00'
graytrace.write('chrome', 'AT-THAT-TIME')
graytrace._now = real_now
graytrace.write('chrome', 'TODAY')
usage = next(x for x in graytrace.__doc__.splitlines() if ' -At' in x)
args = shlex.split(usage.split('graytrace.py', 1)[1].split('[')[0])     # as the shell hands it over
said = io.StringIO()
with contextlib.redirect_stdout(said):
    graytrace.main(args)
check('F6 the documented -At call shows that time, not the last 40 lines',
      'AT-THAT-TIME' in said.getvalue() and 'TODAY' not in said.getvalue(), (args, said.getvalue()))
fresh()

#---- the size limit -------------------------------------------------------------------------------------------------
old_max = graytrace.MAX_BYTES
graytrace.MAX_BYTES = 4000
for i in range(200):
    graytrace.write('page', f'p=fill k=beat n={i} ' + 'y' * 60)
one = graytrace.LOG.with_name('hub-trace.1.log')
sizes = (graytrace.LOG.stat().st_size, one.stat().st_size if one.is_file() else -1)
check('past MAX_BYTES the log moves to hub-trace.1.log; neither file passes the limit',
      one.is_file() and max(sizes) <= graytrace.MAX_BYTES and 'n=199 ' in lines()[-1], sizes)
graytrace.MAX_BYTES = old_max
check('the limit in code is 3 MB (two files: at most 6 MB)', graytrace.MAX_BYTES == 3_000_000, graytrace.MAX_BYTES)
graytrace.LOG.unlink(missing_ok=True)
one.unlink(missing_ok=True)

# ---- Chrome processes -----------------------------------------------------------------------------------------------
def pr(pid, typ, rc=0, made='2026-12-06 20:00:00', b='chrome', mb=100, ext=False, pp=1, auto=False):
    return {'pid': pid, 'b': b, 'type': typ, 'rc': rc, 'made': made, 'mb': mb, 'ext': ext, 'pp': pp, 'auto': auto}


P = graytrace.Procs()
base = [pr(1, 'browser'), pr(2, 'gpu-process'), pr(10, 'renderer', 7783, '2026-12-06 20:22:00'),
        pr(11, 'renderer', 8073, '2026-12-06 22:21:00'), pr(12, 'renderer', 5222, '2026-12-06 22:35:24')]
out = P.check(base)
check('first check: names the browser, GPU and a renderer relaunched before the watch',
      len(out) == 1 and 'browser 1 (since' in out[0] and 'gpu [2]' in out[0] and '3 renderers' in out[0]
      and 'relaunched before the watch: rc=5222 pid=12' in out[0], out)
out = P.check(base[:3] + base[4:])     # rc 8073's process died (pid 11)
check('a renderer that went away is "gone" with its memory', out == [
    'gone chrome renderer rc=8073 pid=11 (made 2026-12-06 22:21:00, 100 MB)'], out)
out = P.check(base[:3] + base[4:] + [pr(20, 'renderer', 8073, '2026-12-06 23:00:00')])
check('the same renderer id in a new process = RELAUNCH', out == [
    'RELAUNCH chrome rc=8073 pid 11 -> 20 made 2026-12-06 23:00:00: its old process had died'], out)
out = P.check([pr(1, 'browser'), pr(3, 'gpu-process', made='2026-12-06 23:01:00'), base[2], base[4],
               pr(20, 'renderer', 8073), pr(21, 'renderer', 9000, ext=True)])
check('a new GPU process = GPU-RESTART; a new renderer is named', sorted(out) == sorted([
    'GPU-RESTART chrome pid 2 -> 3 made 2026-12-06 23:01:00', 'gone chrome gpu-process rc=0 pid=2 (made 2026-12-06 20:00:00, 100 MB)',
    'new chrome renderer rc=9000 pid=21 made 2026-12-06 20:00:00 (extension)']), out)
# 10 Dec 15:09 gray: the hub's renderer was only seen at its death (1194 MB); its growth before must be on record
P3 = graytrace.Procs()
P3.check([pr(1, 'browser'), pr(10, 'renderer', 998, '2026-12-10 10:14:12', mb=1194), pr(11, 'renderer', 5, mb=40),
          pr(12, 'renderer', 7, mb=300), pr(13, 'renderer', 8, mb=90), pr(14, 'renderer', 9, mb=500, ext=True),
          pr(50, 'browser', auto=True), pr(51, 'renderer', 3, mb=4000, pp=50)])
out = getattr(P3, 'sizes', lambda: [])()
check('sizes: the biggest renderers of each browser with their MB, the test browser left out', out == [
    'sizes chrome: 5 renderers 2124 MB; biggest rc=998 pid=10 1194 MB (since 2026-12-10 10:14:12), rc=9 pid=14 500 MB'
    ' (since 2026-12-06 20:00:00, extension), rc=7 pid=12 300 MB (since 2026-12-06 20:00:00)'], out)
check('sizes: written every SIZES_EVERY checks (10 min)', getattr(graytrace, 'SIZES_EVERY', 0) * graytrace.EVERY_S == 600)
P2 = graytrace.Procs()
P2.check([pr(1, 'browser'), pr(10, 'renderer', 50)])
out = P2.check([pr(1, 'browser'), pr(10, 'renderer', 50), pr(11, 'renderer', 50)])
check('a second process with a live id is not a RELAUNCH', out == ['new chrome renderer rc=50 pid=11 made 2026-12-06 20:00:00'], out)

# ---- review F1: two browsers are not one --------------------------------------------------------------------------------
def other(browser, auto=False):
    """A whole second browser: the same renderer id 5 as the first one's."""
    return [pr(browser, 'browser', pp=9, auto=auto), pr(browser + 1, 'gpu-process', pp=browser),
            pr(browser + 10, 'renderer', 5, pp=browser)]


def false_alarm(out):
    return [x for x in out if x.startswith(('GPU-RESTART', 'RELAUNCH'))]


own = [pr(1, 'browser', pp=9), pr(2, 'gpu-process'), pr(10, 'renderer', 5)]
Q = graytrace.Procs()
Q.check(own)
out = Q.check(own + other(100))
check('F1 a second browser starting is no GPU-RESTART and no RELAUNCH, and does not "replace" the first',
      not false_alarm(out) and 'BROWSER-START chrome pid - -> 100 made 2026-12-06 20:00:00' in out, out)
Q.check(own)
out = Q.check(own + other(200))
check('F1 one browser closing and the next opening is no RELAUNCH', not false_alarm(out), out)
out = Q.check(own[:1] + [pr(3, 'gpu-process'), own[2]] + other(200))
check('F1 the first browser\'s own new GPU process is still GPU-RESTART beside a second one',
      false_alarm(out) == ['GPU-RESTART chrome pid 2 -> 3 made 2026-12-06 20:00:00'], out)
G = graytrace.Procs()
G.check(own)
G.check([own[0], own[2]])
out = G.check([own[0], pr(3, 'gpu-process'), own[2]])
check('F1 a GPU restart seen over two checks is still GPU-RESTART', len(false_alarm(out)) == 1, out)
first = graytrace.Procs().check([pr(1, 'browser', pp=9), pr(10, 'renderer', 50)] + other(100))
check('F1 the first check does not read a second browser\'s ids as relaunches',
      len(first) == 2 and not any('relaunched before' in x for x in first), first)
T = graytrace.Procs()
T.check(own)
out = T.check(own + other(300, auto=True))
out += T.check(own)
check('F1 a headless / driven test browser is left out altogether', out == [], out)

# ---- review F5: a log that cannot be renamed or written ---------------------------------------------------------------
class Stop(BaseException):
    pass


class Wake:
    """Stands in for graytrace._wake: ends watch_loop at its second wait."""
    n = 0

    def wait(self, s):
        self.n += 1
        if self.n >= 2:
            raise Stop

    def clear(self):
        pass

    def set(self):
        pass


def run_watch():
    real = graytrace.poll, graytrace._wake
    graytrace.poll, graytrace._wake = (lambda s: {'ev': [], 'pr': own}), Wake()
    try:
        graytrace.watch_loop()
    except Stop:
        return 'alive'
    except Exception as e:  # noqa: BLE001
        return f'died: {e!r}'
    finally:
        graytrace.poll, graytrace._wake = real


def raised(fn):
    try:
        fn()
        return ''
    except Exception as e:  # noqa: BLE001
        return repr(e)


fresh()
graytrace.MAX_BYTES = 400
for i in range(4):
    graytrace.write('page', 'y' * 60)
with graytrace.LOG.open('a', encoding='utf-8'):      # a reader holds it: Windows cannot rename it
    err = raised(lambda: [graytrace.write('page', f'held n={i} ' + 'y' * 60) for i in range(30)])
    check('F5 a log held open at rotation: write() does not raise', not err, err)
    check('F5 ... and a held log still stops growing at 2 x MAX_BYTES', graytrace.LOG.stat().st_size <= 800,
          graytrace.LOG.stat().st_size)
    got = run_watch()
    check('F5 ... and the watch thread lives', got == 'alive', got)
    real_loop = graytrace.watch_loop
    graytrace.watch_loop = lambda: None
    err = raised(graytrace.start)
    graytrace.watch_loop = real_loop
    check('F5 ... and the hub can still start', not err, err)
graytrace.write('page', 'released')
check('F5 released: the next line rotates the log', 'released' in lines()[-1] and graytrace.LOG.stat().st_size <= 400,
      graytrace.LOG.stat().st_size)
real_write = graytrace.write


def boom(*a):
    raise ValueError('boom')


graytrace.write = boom
got = run_watch()
graytrace.write = real_write
check('F5 the watch loop survives a write that fails in any way', got == 'alive', got)
good = graytrace.LOG
graytrace.LOG = tmp                                  # a folder: cannot be opened for writing
err = raised(lambda: graytrace.write('page', 'nowhere'))
graytrace.LOG = good
check('F5 a log that cannot be opened: write() does not raise', not err, err)
graytrace.MAX_BYTES = old_max
fresh()

# ---- Windows events -------------------------------------------------------------------------------------------------
seen = set()
evs = [{'r': 1, 'l': 'System', 't': '2026-12-06 22:35:00', 'p': 'Microsoft-Windows-Kernel-Power', 'i': 566, 'm': 'display'},
       {'r': 2, 'l': 'System', 't': '2026-12-06 22:35:01', 'p': 'Tcpip', 'i': 4266, 'm': 'udp ports'},
       {'r': 3, 'l': 'System', 't': '2026-12-06 22:35:02', 'p': 'Tcpip', 'i': 4201, 'm': 'adapter up'},
       {'r': 4, 'l': 'System', 't': '2026-12-06 22:35:03', 'p': 'Microsoft-Windows-Kernel-PnP', 'i': 219, 'm': 'driver'}]
out = graytrace.events(evs, seen)
check('Windows events: Kernel-Power kept, Tcpip/Kernel-PnP only their own ids', [x.split()[3] for x in out] == [
    'Microsoft-Windows-Kernel-Power/566', 'Tcpip/4266'], out)
check('each event record is written once', graytrace.events(evs, seen) == [])

# ---- POST /api/trace on a private server -----------------------------------------------------------------------------
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{srv.server_address[1]}/'


def post(body, ctype='application/json'):
    req = urllib.request.Request(url + 'api/trace', data=body if isinstance(body, bytes) else json.dumps(body).encode(),
                                 headers={'Content-Type': ctype}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


check('POST /api/trace writes a line', post({'p': 'http', 'k': 'beat', 'vis': 'hidden'}) == (200, {'ok': True})
      and 'p=http k=beat vis=hidden' in lines()[-1], lines()[-1:])
check('POST /api/trace must be JSON', post(b'p=1', 'text/plain')[0] == 415)
check('POST /api/trace refuses a body over 4 KB', post({'p': 'big', 'x': 'z' * 5000})[0] == 400)

# ---- the real page in a browser -------------------------------------------------------------------------------------
if '-NoBrowser' not in sys.argv:
    shutil.copy(server.TODO, tmp / 'TODO.md')
    server.TODO = tmp / 'TODO.md'
    (tmp / 'plugins').mkdir()
    server.PLUGINS = tmp / 'plugins'     # no live terminal frame
    graytrace.LOG.unlink(missing_ok=True)
    graytrace._pages.clear()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        def launch():
            for ch in ('msedge', 'chrome'):
                try:
                    return pw.chromium.launch(channel=ch, args=['--use-angle=d3d11', '--ignore-gpu-blocklist'])
                except Exception:  # noqa: BLE001
                    continue
            return pw.chromium.launch()

        def owner_context(br):
            """Pages that look like the owner's own tab: not driven, not headless (else never judged)."""
            probe = br.new_page()
            ua = probe.evaluate('navigator.userAgent').replace('HeadlessChrome', 'Chrome')
            probe.close()
            ctx = br.new_context(viewport={'width': 1440, 'height': 1000}, user_agent=ua)
            ctx.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false})")
            return ctx

        browser = launch()
        page = owner_context(browser).new_page()
        for r_ in ('launch', 'login', 'driver'):
            page.route(f'**/api/{r_}', lambda r: r.fulfill(status=418, body='{"error": "test: no"}') if r.request.method == 'POST' else r.continue_())

        def wait_for(pred, s=12):
            end = time.time() + s
            while time.time() < end:
                got = [x for x in lines() if pred(x)]
                if got:
                    return got
                time.sleep(0.25)
            return []

        page.goto(url)
        load = wait_for(lambda x: ' k=load ' in x)
        check('the page sends a load line (how it was opened, its size and browser)',
              load and 'nav=navigate' in load[0] and 'w=1440' in load[0] and 'ua=' in load[0], load)
        beat = wait_for(lambda x: ' k=beat ' in x)
        b = beat[0] if beat else ''
        raf = int(re.search(r' raf=(-?\d+)', b).group(1)) if ' raf=' in b else -9
        cost = float(re.search(r' cost=([\d.]+)', b).group(1)) if ' cost=' in b else -1
        check('a beat within 5 s: visible, frames drawn, overlay, middle element, planets probe',
              beat and 'vis=visible' in b and raf > 0 and 'over=' in b and 'mid=' in b and 'gl=' in b and 'heap=' in b, b)
        check(f'a beat costs almost nothing: {cost} ms of work every 15 s (raf counted {raf} frames in 500 ms)',
              0 <= cost < 5, cost)
        procs = graytrace.poll(5)['pr']
        driven = [x for x in procs if x.get('auto') and x['type'] == 'browser']
        check('F1 the real process query marks this test browser and names each child\'s parent',
              driven and any(x.get('pp') == driven[0]['pid'] and x['type'] == 'renderer' for x in procs), driven)
        said = graytrace.Procs().check(procs)
        check('F1 ... and the watch says nothing of it', driven and not any(f"browser {d['pid']} " in x for d in driven
              for x in said), said)
        page.goto(url + '#backlog')
        page.wait_for_selector('canvas.galaxy-bg', timeout=15000)
        page.wait_for_timeout(500)
        page.evaluate('''() => { const cv = document.querySelector('canvas.galaxy-bg');
            const gl = cv.getContext('webgl2') || cv.getContext('webgl'); gl.getExtension('WEBGL_lose_context').loseContext() }''')
        lost = wait_for(lambda x: 'ev=webgl-lost' in x, 5)
        check('a lost WebGL context is a line at once (which canvas)', lost and 'what=canvas.galaxy-bg' in lost[0], lost)
        page.reload()
        new = wait_for(lambda x: 'NEW PAGE (reload)' in x)
        check('a reload is a NEW PAGE line naming the page before and when it was last heard',
              new and 'was last heard' in new[0] and 'GRAY?' not in new[0], new)
        # a page that hangs (its script never ends: no beat, no goodbye, the screen keeps its last frame) is found by
        # itself, then the page opened after it names it. (Page.crash is not used: Playwright never returns from it.)
        dead = new[0].split('p=')[1].split()[0]
        wait_for(lambda x: ' k=beat ' in x and f'p={dead} ' in x)
        page.evaluate('setTimeout(() => { for (;;) {} }, 50)')
        # real clock, limit one beat (15 s) + 2 s: a live page beats in time and is never named; the hung one misses it
        graytrace.SILENT_VISIBLE_S = graytrace.BEAT_S + 2
        out, end = [], time.time() + 25
        while not out and time.time() < end:
            out = graytrace.silent_check()
            time.sleep(0.5)
        check('a hung page is found by itself (no owner report): GRAY? with its id and the time of its last word',
              [x.split()[0] for x in out] == [f'p={dead}'] and 'went silent at' in out[0], out)
        p2 = owner_context(browser).new_page()
        p2.goto(url)
        back = wait_for(lambda x: 'GRAY? NEW PAGE' in x)
        check('the page opened after it says GRAY? NEW PAGE naming the dead one', back and f'p={dead}' in back[0], back)
        graytrace.SILENT_VISIBLE_S = 4 * graytrace.BEAT_S
        browser.close()

        # review F4: test pages closed by browser.close() (no pagehide), and a goodbye after an error burst
        time.sleep(1)
        fresh()
        b2 = launch()
        own_page = owner_context(b2).new_page()
        own_page.goto(url)
        wait_for(lambda x: ' k=beat ' in x)
        own_page.evaluate('''() => { for (let i = 0; i < 25; i++) window.dispatchEvent(new ErrorEvent('error', { message: 'burst' }));
            window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })) }''')
        bye = wait_for(lambda x: 'ev=pagehide' in x, 5)
        errors = len([x for x in lines() if 'ev=error' in x])
        check('F4 pagehide is not held back by the 20-a-minute cap (which still holds for errors)', bye and 0 < errors <= 20,
              (errors, bye))
        own_page.close()
        fresh()
        b2.new_page().goto(url)                          # driven by a test, no ?watch=1
        owner_context(b2).new_page().goto(url + '?watch=1')
        end = time.time() + 12
        while time.time() < end and len({x.split(' p=')[1].split()[0] for x in lines() if ' k=beat ' in x}) < 2:
            time.sleep(0.25)
        b2.close()
        time.sleep(1)
        out = graytrace.silent_check(time.time() + 400)
        check('F4 a driven page and a ?watch=1 page closed by browser.close() are no gray',
              len([x for x in lines() if ' k=load ' in x]) == 2 and not any('ev=pagehide' in x for x in lines()) and out == [], out)
    print('\n'.join(lines()[-8:]))
print(f'{"OK" if not fails else f"{fails} FAILED"}: test_graytrace')
sys.exit(1 if fails else 0)
