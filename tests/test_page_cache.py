"""TASK-718 (10 Dec 2026 gray at 15:09): the owner's hub tab, open from 10:14 until its renderer died, sent no trace
lines at all, although the bundle built at 07:53 and 09:06 has the trace. The server sent index.html with Last-Modified
and no Cache-Control, so Chrome may take it from its cache WITHOUT asking (heuristic freshness: a tenth of its age), and
an hub opened by a normal navigation (a typed address, a restored or discarded tab, a link) then runs an old bundle.
Checks, on a private server with a temp app/dist (never the live hub):
  headers  index.html and the root files say Cache-Control: no-cache (asked again each time, 304 if unchanged);
           Vite's hashed /assets/ files are immutable, a missing one is a 404 that is never kept;
           /api answers stay no-store
  browser  a page opened, the app rebuilt, the hub opened again by a plain navigation: it runs the NEW build
  py -3 F:/development/hub/tests/test_page_cache.py [-NoBrowser]
"""
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import server  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


dist = Path(tempfile.mkdtemp(prefix='hub-cache-')) / 'dist'
(dist / 'assets').mkdir(parents=True)
OLD = time.time() - 30 * 86400      # a build a month old: Chrome would think its copy fresh for about 3 days


def build(v, h):
    """One app build: index.html naming its hashed bundle, the way Vite writes it."""
    (dist / 'assets' / f'index-{h}.js').write_text(f"document.title = 'build {v}'", encoding='utf-8')
    (dist / 'index.html').write_text(f'<!doctype html><title>-</title><script type="module" src="/assets/index-{h}.js">'
                                     '</script><div id="root"></div>', encoding='utf-8')


build(1, 'AAAA1111')
for f in (dist / 'index.html', dist / 'assets' / 'index-AAAA1111.js'):
    os.utime(f, (OLD, OLD))
server.DIST = dist
srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{srv.server_address[1]}/'


def head(path):
    with urllib.request.urlopen(url + path, timeout=10) as r:
        return r.headers.get('Cache-Control') or ''


cc = head('')
check('the page (/) is asked again every time: Cache-Control no-cache', 'no-cache' in cc or 'no-store' in cc, cc)
cc = head('index.html')
check('/index.html: no-cache', 'no-cache' in cc or 'no-store' in cc, cc)
cc = head('assets/index-AAAA1111.js')
check('a hashed /assets/ file is kept for good (immutable)', 'immutable' in cc, cc)
try:
    head('api/no-such-route')
    cc = 'answered 200'
except urllib.error.HTTPError as e:     # a 404 JSON answer from send_json
    cc = e.headers.get_all('Cache-Control') or []
check('an /api answer keeps its one no-store', cc == ['no-store'], cc)

def missing(path):
    try:
        head(path)
        return 200, ''
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get('Cache-Control') or ''


code, cc = missing('assets/index-NOTYET.js')     # asked while npm run build is writing dist, or after a rollback
check('a MISSING /assets/ file is a 404 that is never kept (no-store)', code == 404 and cc == 'no-store', (code, cc))

if '-NoBrowser' not in sys.argv:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        def launch():
            for ch in ('msedge', 'chrome'):
                try:
                    return pw.chromium.launch(channel=ch)
                except Exception:  # noqa: BLE001
                    continue
            return pw.chromium.launch()

        browser = launch()
        ctx = browser.new_context()           # one profile, one HTTP cache (no page.route: it would turn the cache off)
        page = ctx.new_page()
        page.goto(url)
        page.wait_for_function("document.title !== '-'", timeout=10000)
        check('first open runs build 1', page.title() == 'build 1', page.title())
        build(2, 'BBBB2222')                  # npm run build while the tab is open
        page2 = ctx.new_page()
        page2.goto(url)                       # the owner opens the hub again: a typed address, a restored tab
        page2.wait_for_function("document.title !== '-'", timeout=10000)
        check('the hub opened again after a build runs the NEW build (not a cached old index.html)',
              page2.title() == 'build 2', page2.title())
        page.goto(url)                        # the same tab navigated to the hub again
        page.wait_for_function("document.title !== '-'", timeout=10000)
        check('the same tab navigated again runs the new build', page.title() == 'build 2', page.title())
        page.reload()
        page.wait_for_function("document.title !== '-'", timeout=10000)
        check('a reload with nothing new still works (304 path)', page.title() == 'build 2', page.title())
        (dist / 'index.html').write_text('<!doctype html><title>-</title><script type="module" '
                                         'src="/assets/index-CCCC3333.js"></script><div id="root"></div>', encoding='utf-8')
        later = time.time() + 5               # else the same second as build 2: a 304, and the old page stays
        os.utime(dist / 'index.html', (later, later))
        late = ctx.new_page()
        with late.expect_response('**/assets/index-CCCC3333.js') as r:
            late.goto(url)                    # the page is there, its bundle not yet
        check('the bundle not there yet answers 404', r.value.status == 404, r.value.status)
        (dist / 'assets' / 'index-CCCC3333.js').write_text("document.title = 'build 3'", encoding='utf-8')
        late.reload()
        try:
            late.wait_for_function("document.title !== '-'", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        check('a reload after the file exists asks for it again (the 404 was not kept)', late.title() == 'build 3',
              late.title())
        browser.close()

srv.shutdown()
print(f'{"OK" if not fails else "FAILED"}: {fails} failed')
sys.exit(1 if fails else 0)
