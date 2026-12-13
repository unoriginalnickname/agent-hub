"""Off-screen shot of the accounts (TASK-653; since 3 Dec 2026 the Agents tab with one planet per account): a headless
Edge (Playwright, real GPU via d3d11; swiftshader gives no WebGL here) opens the hub, waits for the account rows, checks
every planet was painted (the shared WebGL renderer draws into each planet's 2D canvas), writes a full-page PNG.

  py -3 tests/pool_shot.py -Out <png> -Url http://127.0.0.1:8771/     shoot a hub that is already running
  py -3 tests/pool_shot.py -Out <png> -Fake                            serve the hub in-process on six FAKE slots
                                                                      (active, cooling, ending+burn, lapsed, fresh,
                                                                      renew advice); the real accounts are not read
Nothing opens on screen. Exit 0 when every account row has a painted planet and the PNG exists, else 1.
"""
import argparse
import json
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402

ARGS = ['--use-angle=d3d11', '--ignore-gpu-blocklist']


def fake_registry(root: Path) -> Path:
    now = datetime.now(timezone.utc)
    today = now.astimezone().date()

    def slot(i, login, five_used=None, week_used=None, week_reset=None, plan_days=30):
        f = root / i
        f.mkdir()
        (f / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': login}}), encoding='utf-8')
        if five_used is not None:
            rl = {'five_hour': {'used_percentage': five_used, 'resets_at': (now + timedelta(hours=2)).timestamp()},
                  'seven_day': {'used_percentage': week_used,
                                'resets_at': (week_reset or now + timedelta(days=4)).timestamp()}}
            (f / 'usage-latest.json').write_text(json.dumps({'at': now.isoformat(), 'rate_limits': rl}), encoding='utf-8')
        return {'id': i, 'label': i.capitalize(), 'folder': str(f), 'email': login,
                'plan_ends': (today + timedelta(days=plan_days)).isoformat()}

    slots = [slot('active', 'a@x', 30, 40, plan_days=40),
             slot('renewed', 'b@x', 0, 100, now + timedelta(days=6), plan_days=60),
             slot('ending', 'c@x', 0, 45, now + timedelta(days=2), plan_days=4),
             slot('lapsed', 'd@x', 0, 0, plan_days=-2),
             slot('fresh', 'e@x', plan_days=25),
             slot('dry', 'f@x', 0, 100, now + timedelta(days=8), plan_days=5)]
    reg = root / 'accounts.json'
    reg.write_text(json.dumps({'slots': slots}), encoding='utf-8')
    return reg


def shoot(url: str, out: Path, size: str) -> int:
    from playwright.sync_api import sync_playwright
    w, h = (int(x) for x in size.split('x'))
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel='msedge', headless=True, args=ARGS)
        page = b.new_page(viewport={'width': w, 'height': h})
        # only the hub itself loads: a framed live terminal page would size the owner's consoles (3 Dec 2026, it did)
        hub = url.split('/', 3)[:3]
        page.route('**/*', lambda r: r.continue_() if r.request.url.split('/', 3)[:3] == hub or r.request.url.startswith('data:')
                   else r.abort())
        page.goto(url + ('&' if '?' in url else '?') + 'watch=1')
        page.wait_for_selector('.arow canvas.pl', timeout=20000)
        page.wait_for_timeout(3000)
        rows = page.locator('.arow').count()
        # a planet is painted when some pixel is bright (no WebGL = the 2D canvas stays empty)
        lit = page.evaluate("""() => [...document.querySelectorAll('.arow canvas.pl')].filter(c => {
            const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data
            for (let i = 3; i < d.length; i += 4) if (d[i - 1] + d[i - 2] + d[i - 3] > 120) return true
            return false }).length""")
        page.screenshot(path=str(out), full_page=True)
        b.close()
    print(f'account rows: {rows}  painted planets: {lit}')
    ok = rows > 0 and lit == rows and out.is_file() and out.stat().st_size > 10_000
    print(f'{out} {out.stat().st_size if out.is_file() else 0} bytes from {url}: {"OK" if ok else "FAIL"}')
    return 0 if ok else 1


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog='pool_shot.py')
    ap.add_argument('-Out', required=True)
    ap.add_argument('-Url')
    ap.add_argument('-Fake', action='store_true')
    ap.add_argument('-Size', default='1700x1000')
    a = ap.parse_args(argv)
    out = Path(a.Out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    if a.Url:
        return shoot(a.Url, out, a.Size)
    if not a.Fake:
        print('give -Url or -Fake'); return 2
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        reg = fake_registry(Path(tmp))
        real_status = server.status
        server.status = lambda now=None, registry=reg: real_status(now, registry)
        server.TODO = Path(tmp) / 'TODO.md'      # the owner's TODO.md is never read or written here
        server.PLUGINS = Path(tmp) / 'plugins'   # no plug-ins: the live terminal page is never framed here
        server.PLUGINS.mkdir()
        srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            return shoot(f'http://127.0.0.1:{srv.server_address[1]}/', out, a.Size)
        finally:
            srv.shutdown()


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
