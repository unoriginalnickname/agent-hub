"""Off-screen shot of one plug-in tab of the hub (TASK-656), optionally typing into it like the owner would.
Serves the hub in-process on a free port with the given plug-in folder; a headless Edge (Playwright) opens /#<id>.
Nothing opens on screen.

  py -3 tests/plugin_shot.py -Plugins <dir> -Id <plug-in id> -Out <png> [-Type "text"] [-Size 1600x1000]

-Type clicks into the tab's frame and types the text and Enter (an xterm page gets it as keystrokes).
Prints the /api/plugins entry; exit 0 when the PNG exists and is not tiny, else 1.
"""
import argparse
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402

MIN_BYTES = 10_000


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog='plugin_shot.py')
    ap.add_argument('-Plugins', required=True)
    ap.add_argument('-Id', required=True)
    ap.add_argument('-Out', required=True)
    ap.add_argument('-Type', default=None)
    ap.add_argument('-Size', default='1600x1000')
    a = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright
    server.PLUGINS = Path(a.Plugins).resolve()
    entry = next((p for p in server.plugins()['plugins'] if p['id'] == a.Id), None)
    shown = dict(entry or {}, page=(entry or {}).get('page') and '<filled, token hidden>')
    print('plug-in:', json.dumps(shown))
    out = Path(a.Out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # without -Type the shot only watches: a framed terminal page then never sizes the owner's consoles
    url = f'http://127.0.0.1:{srv.server_address[1]}/' + ('' if a.Type is not None else '?watch=1') + f'#{a.Id}'
    w, h = (int(x) for x in a.Size.split('x'))
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(channel='msedge', headless=True, args=['--disable-gpu', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'])
            page = b.new_page(viewport={'width': w, 'height': h})
            page.goto(url)
            page.wait_for_timeout(4000)
            if a.Type is not None:
                frame = page.frame_locator('iframe.plugin-frame:visible')
                frame.locator('.xterm-screen:visible').first.click()
                page.keyboard.type(a.Type, delay=30)
                page.keyboard.press('Enter')
                page.wait_for_timeout(2500)
            page.screenshot(path=str(out))
            b.close()
    finally:
        srv.shutdown()
    size = out.stat().st_size if out.exists() else 0
    print(f'{out} {size} bytes from {url}')
    return 0 if size >= MIN_BYTES else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
