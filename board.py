"""board.py: the real Backlog.md board inside the hub (owner 10 Dec 2026: the hub's own backlog view is gone; the
Backlog tab frames `backlog browser`, so tasks are read and acted on as in Backlog.md).

The hub's server starts `backlog browser` on the Fallout folder when nothing serves it, and starts it again when it
dies or stops answering. One that already serves this folder on the port (started by hand, or left by the hub before
a restart) is used as it is. It is never stopped by the hub, so a hub restart does not take the board away.
GET /api/board -> {url, running, error}. Output of the child: cache/board.log (the last start only).
env HUB_BOARD = the backlog executable to run.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import onpath

HERE = Path(__file__).resolve().parent
ROOT = Path('F:/development/fallout')
PORT = 6420              # default_port in the Fallout backlog.config.yml
EVERY_S = 5.0            # how often the board is looked at
HUNG_S = 30.0            # our own process alive but silent this long: killed, then started again
LOG = HERE / 'cache' / 'board.log'
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def executable() -> str | None:
    """backlog's own program. The npm 'backlog' command is a shim around node around it: killing the shim on Windows
    can leave the program holding the port."""
    if os.environ.get('HUB_BOARD'):
        return os.environ['HUB_BOARD']
    shim = onpath.which('backlog')
    if not shim:
        return None
    real = sorted(Path(shim).parent.glob('node_modules/backlog.md/node_modules/backlog.md-*/backlog.exe'))
    return str(real[0]) if real else shim


class Board:
    def __init__(self, root: Path = ROOT, port: int = PORT, command: list | None = None, log: Path = LOG,
                 hung_s: float = HUNG_S):
        self.root, self.port, self.command, self.log, self.hung_s = Path(root), port, command, Path(log), hung_s
        self.url = f'http://127.0.0.1:{port}/'
        self.child = None
        self.heard = 0.0       # when it last answered, or was started
        self.running = False
        self.error = None
        self.thread = None

    def status(self) -> dict:
        return {'url': self.url, 'running': self.running, 'error': self.error}

    def probe(self) -> str:
        """'ours' = a board of this folder answers; 'other' = something else does; 'none' = no answer."""
        try:
            with NO_PROXY.open(self.url + 'api/status', timeout=2) as r:
                d = json.loads(r.read(100_000))
        except urllib.error.HTTPError:
            return 'other'
        except (OSError, urllib.error.URLError):
            return 'none'
        except ValueError:
            return 'other'
        path = d.get('projectPath') if isinstance(d, dict) else None
        same = path and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(self.root))
        return 'ours' if same else 'other'

    def spawn(self):
        cmd = self.command
        if not cmd:
            exe = executable()
            if not exe:
                self.error = 'the backlog command is not on PATH'
                return
            cmd = [exe, 'browser', '--port', str(self.port), '--no-open']
        try:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log, 'wb') as out:
                self.child = subprocess.Popen(cmd, cwd=str(self.root), stdin=subprocess.DEVNULL, stdout=out,
                                              stderr=subprocess.STDOUT,
                                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as e:
            self.error = f'backlog browser did not start: {e}'
            return
        self.heard = time.monotonic()

    def check(self):
        """One look: note the state; start the board when nothing serves it, kill our own when it hangs."""
        found = self.probe()
        self.running = found == 'ours'
        if found == 'ours':
            self.heard, self.error = time.monotonic(), None
        elif found == 'other':
            self.error = f'port {self.port} is taken by something else than the board of {self.root}'
        elif self.child is None:
            self.spawn()
        elif self.child.poll() is not None:
            self.error = f'backlog browser ended (code {self.child.returncode}), starting it again; see {self.log}'
            self.spawn()
        elif time.monotonic() - self.heard > self.hung_s:
            self.child.kill()
            self.error = 'backlog browser stopped answering, starting it again'

    def watch(self, every: float):
        while True:
            try:
                self.check()
            except Exception as e:   # noqa: BLE001 - the watcher must outlive any one bad look
                self.running, self.error = False, f'{type(e).__name__}: {e}'
            time.sleep(every)

    def start(self, every: float = EVERY_S):
        """Watch it from now on (the hub's server calls this once; nothing else spawns anything)."""
        if self.thread is None:
            self.thread = threading.Thread(target=self.watch, args=(every,), daemon=True, name='board')
            self.thread.start()


BOARD = Board()
