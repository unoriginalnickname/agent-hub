"""board.py, the Backlog.md board the hub keeps running (owner 10 Dec 2026): started when nothing serves the folder,
started again when it dies or hangs, one already running is used, a stranger on the port is left alone; GET /api/board.
The board here is a stand-in process on a free port: the real `backlog browser` is never started.
  py -3 F:/development/hub/tests/test_board.py
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import board  # noqa: E402
import server  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def until(b, cond, seconds=15):
    """b.check() until cond() holds."""
    end = time.time() + seconds
    while time.time() < end:
        b.check()
        if cond():
            return True
        time.sleep(0.1)
    return False


tmp = Path(tempfile.mkdtemp(prefix='hub-board-'))
root = tmp / 'work'
root.mkdir()
# the stand-in: GET /api/status names the folder it was started in, as `backlog browser` does
(tmp / 'fake.py').write_text("""import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = json.dumps({'projectPath': os.getcwd()}).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()
""", encoding='utf-8')
# executable(): the hub's own backlog.py is not the backlog program. On Windows shutil.which looks in the current folder
# first, and PATHEXT here has .PY, so the server (cwd = hub) got .\\backlog.PY: WinError 193 (10 Dec 2026)
npm = tmp / 'npm'
exe = npm / 'node_modules/backlog.md/node_modules/backlog.md-windows-x64/backlog.exe'
exe.parent.mkdir(parents=True)
exe.write_bytes(b'')
for p in (npm / 'backlog', npm / 'backlog.cmd'):
    p.write_text('', encoding='utf-8')
    p.chmod(0o755)
trap = tmp / 'trap'
trap.mkdir()
(trap / 'backlog.py').write_text('', encoding='utf-8')
was_cwd, was_env = os.getcwd(), dict(os.environ)
try:
    os.chdir(trap)
    os.environ.pop('HUB_BOARD', None)
    os.environ.pop('NoDefaultCurrentDirectoryInExePath', None)   # agent shells set it, Open hub.cmd does not
    os.environ['PATH'], os.environ['PATHEXT'] = str(npm), '.COM;.EXE;.BAT;.CMD;.PY'
    got = board.executable()
    check('a backlog.py in the current folder is not taken for the program', got and Path(got) == exe, got)
finally:
    os.chdir(was_cwd)
    os.environ.clear()
    os.environ.update(was_env)

port = free_port()
b = board.Board(root=root, port=port, command=[sys.executable, str(tmp / 'fake.py'), str(port)], log=tmp / 'board.log')
other = None
try:
    check('before the first look: not running, no error', b.status() == {'url': f'http://127.0.0.1:{port}/', 'running': False, 'error': None},
          b.status())
    check('nothing on the port: it is started, in the folder', until(b, lambda: b.running) and b.child is not None, b.status())
    first = b.child
    b.check()
    check('a running one is not started twice', b.child is first and first.poll() is None)

    first.kill()
    first.wait()
    b.check()
    check('it died: not running, said so, and started again', not b.running and 'ended' in (b.error or '') and b.child is not first,
          b.status())
    check('and it is back, the error gone', until(b, lambda: b.running) and b.error is None, b.status())

    adopt = board.Board(root=root, port=port, command=[sys.executable, '-c', 'raise SystemExit(1)'], log=tmp / 'adopt.log')
    adopt.check()
    check('one already serving this folder is used, nothing started', adopt.running and adopt.child is None, adopt.status())

    stranger = board.Board(root=tmp, port=port, command=[sys.executable, '-c', 'raise SystemExit(1)'], log=tmp / 'x.log')
    stranger.check()
    check("another folder's board on the port: left alone, said so", not stranger.running and stranger.child is None
          and 'taken' in (stranger.error or ''), stranger.status())

    hung = board.Board(root=root, port=free_port(), command=[sys.executable, '-c', 'import time; time.sleep(60)'],
                       log=tmp / 'hung.log', hung_s=0.5)
    hung.check()
    other = hung.child
    time.sleep(0.8)
    hung.check()
    other.wait(timeout=10)
    check('alive but silent too long: killed', other.poll() is not None and 'stopped answering' in (hung.error or ''), hung.status())
    hung.check()
    check('and started again', hung.child is not other and hung.child.poll() is None)
    other = hung.child

    srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    board.BOARD = b
    with urllib.request.urlopen(f'http://127.0.0.1:{srv.server_address[1]}/api/board', timeout=10) as r:
        got = json.loads(r.read())
    check('GET /api/board gives the board address and whether it runs', got == {'url': b.url, 'running': True, 'error': None}, got)
    srv.shutdown()
finally:
    for p in (b.child, other):
        if p and p.poll() is None:
            p.kill()
            p.wait()

print(f'hub board tests: {fails} failed')
sys.exit(1 if fails else 0)
