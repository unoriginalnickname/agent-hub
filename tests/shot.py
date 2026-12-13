"""Off-screen shot of the hub page: serves the hub in-process on a free port against a COPY of TODO.md,
then a headless browser writes a PNG. Nothing opens on screen; the real TODO.md is never written.

  py -3 tests/shot.py -Out <png> [-Todo <md>] [-Size 1600x1000] [-Theme dark|light] [-Tab agents|backlog|todo] [-Gpu]

The page opens as ?watch=1: framed plug-in pages only watch (the live terminal never takes this copy's size).
-Theme opens the page as ?theme=<name>. -Gpu draws the 3D stage with the real GPU (d3d11) instead of swiftshader,
which cannot make WebGL here, so without it the shot has no 3D stage.

-Todo defaults to a temp copy of the hub's TODO.md. Exit 0 when the PNG exists and is not tiny, else 1.
"""
import argparse, shutil, sys, tempfile, threading
import subprocess
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402

BROWSERS = (r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
            r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
            r'C:\Program Files\Google\Chrome\Application\chrome.exe')
MIN_BYTES = 10_000


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog='shot.py')
    ap.add_argument('-Out', required=True)
    ap.add_argument('-Todo', default=None)
    ap.add_argument('-Size', default='1600x1000')
    ap.add_argument('-Theme', default=None)
    ap.add_argument('-Tab', default=None)
    ap.add_argument('-Gpu', action='store_true')
    ap.add_argument('-NoPlugins', action='store_true')  # no plug-in frames: a live page's endless stream never lets the shot finish
    a = ap.parse_args(argv)
    browser = next((b for b in BROWSERS if Path(b).exists()), None)
    if not browser:
        print('no headless browser found'); return 1
    out = Path(a.Out).resolve(); out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        todo = Path(tmp) / 'TODO.md'
        shutil.copy(a.Todo or server.TODO, todo)
        server.TODO = todo  # the server writes only this copy
        if a.NoPlugins:
            (Path(tmp) / 'plugins').mkdir()
            server.PLUGINS = Path(tmp) / 'plugins'
        srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        # ?watch=1: a framed terminal page only watches (never sizes the owner's consoles, never types)
        url = f'http://127.0.0.1:{srv.server_address[1]}/?watch=1' + (f'&theme={a.Theme}' if a.Theme else '') + (f'#{a.Tab}' if a.Tab else '')
        gpu = ['--use-angle=d3d11', '--ignore-gpu-blocklist'] if a.Gpu else ['--disable-gpu', '--use-angle=swiftshader']
        cmd = [browser, '--headless=new', *gpu, '--no-first-run',
               f'--user-data-dir={Path(tmp) / "profile"}', f'--window-size={a.Size.replace("x", ",")}',
               '--virtual-time-budget=8000', f'--screenshot={out}', url]
        try:
            subprocess.run(cmd, timeout=90, capture_output=True)
        except subprocess.TimeoutExpired:
            print('browser timed out')
        finally:
            srv.shutdown()
    size = out.stat().st_size if out.exists() else 0
    print(f'{out} {size} bytes from {url}')
    return 0 if size >= MIN_BYTES else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
