"""start.py marks the start folder trusted on every account BEFORE it asks the hub, so a new tab never sits at
"trust this folder?" even when the running hub server is old code that never marks it (owner 4 Dec 2026, Ember:
"the 1000th time ... PERMANENT FIX AND CREATE TESTS FOR IT NOW"). The hub here is a fake that, like the old server,
marks nothing: it only records whether the folder was already trusted when the launch request came in.
  py -3 F:/development/hub/tests/test_start_trust.py
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import start  # noqa: E402

fails = 0


def check(name, ok, detail=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  {detail}'))
    fails += 0 if ok else 1


def trusted(acct: Path, folder: Path) -> bool:
    data = json.loads((acct / '.claude.json').read_text(encoding='utf-8'))
    return any(k.lower() == start_key(folder) and v.get('hasTrustDialogAccepted')
               for k, v in data.get('projects', {}).items())


def start_key(folder: Path) -> str:
    return os.path.abspath(str(folder)).replace('\\', '/').rstrip('/').lower()


tmp = Path(tempfile.mkdtemp(prefix='hub-start-trust-'))
home = tmp / 'home'
accts = [home / '.claude-account1', home / '.claude-account2', home / '.claude-account3']
for a in accts:
    a.mkdir(parents=True)
    (a / '.claude.json').write_text(json.dumps({'projects': {}, 'other': 1}), encoding='utf-8')
(home / '.claude-account-notes.txt').write_text('a file, not an account', encoding='utf-8')
work = tmp / 'agent-folder'
work.mkdir()

# --- trust_everywhere on its own
NOREG = tmp / 'no-registry.json'   # never the real accounts.json in a test
out = start.trust_everywhere(str(work), None, home=str(home), registry=NOREG)
check('trust_everywhere: no failure lines', out == [], out)
check('trust_everywhere: every account trusts the folder', all(trusted(a, work) for a in accts))
check('trust_everywhere: other keys of .claude.json kept',
      all(json.loads((a / '.claude.json').read_text(encoding='utf-8')).get('other') == 1 for a in accts))
check('trust_everywhere: a second time is quiet', start.trust_everywhere(str(work), None, home=str(home), registry=NOREG) == [])

# --- main(): the folder is trusted before the (old, non-marking) hub is asked
work2 = tmp / 'agent-folder-2'
work2.mkdir()
seen = {}


class OldHub(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        seen['body'] = body
        seen['trusted_at_launch'] = [trusted(a, work2) for a in accts]
        data = json.dumps({'ok': True, 'tab': '99'}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def run_main(args):
    """start.main against the fake old hub, with a fake home and never the real accounts or agent terminal."""
    srv = ThreadingHTTPServer(('127.0.0.1', 0), OldHub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old_env = {k: os.environ.get(k) for k in ('USERPROFILE', 'HOME', 'AGENT_TERM_TAB', 'AGENT_TERM_SERVER')}
    os.environ['USERPROFILE'] = os.environ['HOME'] = str(home)
    os.environ.pop('AGENT_TERM_TAB', None)
    os.environ.pop('AGENT_TERM_SERVER', None)
    real = start.account_dirs
    start.account_dirs = lambda h=None, registry=None: real(str(home), NOREG)
    try:
        return start.main(args + ['-Port', str(srv.server_address[1])])
    finally:
        start.account_dirs = real
        srv.shutdown()
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


rc = run_main(['-Folder', str(work2)])
check('main: the hub was asked and answered', rc == 0 and seen.get('body', {}).get('folder') == str(work2), seen)
check('main: every account already trusted the folder when the hub got the launch',
      seen.get('trusted_at_launch') == [True, True, True], seen.get('trusted_at_launch'))

# --- trying to break it (owner: "TRY TO BREAK IT")
def acct(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / '.claude.json').write_text(json.dumps({'projects': {}}), encoding='utf-8')
    return path


# 1. an accounts.json slot that is NOT ~/.claude-account*: still marked; a missing slot folder is skipped
odd = acct(tmp / 'elsewhere' / 'slot-x')
reg = tmp / 'accounts.json'
reg.write_text(json.dumps({'slots': [{'id': 'x', 'folder': str(odd)}, {'id': 'gone', 'folder': str(tmp / 'gone')},
                                     {'id': 'a1', 'folder': str(accts[0])}]}), encoding='utf-8')
w = tmp / 'w-registry'
w.mkdir()
out = start.trust_everywhere(str(w), None, home=str(home), registry=reg)
check('break 1: a registry slot outside the home folder is marked', trusted(odd, w), out)
check('break 1: the home accounts too, a missing slot folder skipped, no failure', all(trusted(a, w) for a in accts)
      and out == [], out)
check('break 1: an account listed twice (registry + home) is one account',
      len([d for d in start.account_dirs(str(home), reg) if os.path.normcase(str(d)) == os.path.normcase(str(accts[0]))]) == 1)

# 2. a broken accounts.json: falls back to the home accounts
bad = tmp / 'bad.json'
bad.write_text('{not json', encoding='utf-8')
w = tmp / 'w-badreg'
w.mkdir()
check('break 2: unreadable accounts.json still marks every home account',
      start.trust_everywhere(str(w), None, home=str(home), registry=bad) == [] and all(trusted(a, w) for a in accts))

# 3. an account never logged in (no .claude.json): said, nothing created
empty_home = tmp / 'home-empty'
(empty_home / '.claude-account9').mkdir(parents=True)
out = start.trust_everywhere(str(w), None, home=str(empty_home), registry=NOREG)
check('break 3: an account without .claude.json is reported, not created',
      len(out) == 1 and 'no-file' in out[0] and not (empty_home / '.claude-account9' / '.claude.json').exists(), out)

# 4. a folder inside a git repo: claude asks for the repo root; both the root and the folder are marked
repo = tmp / 'repo'
(repo / '.git').mkdir(parents=True)
sub = repo / 'council' / 'agents' / 'Someone'
sub.mkdir(parents=True)
start.trust_everywhere(str(sub), None, home=str(home), registry=NOREG)
check('break 4: subfolder of a repo: repo root and subfolder both trusted',
      all(trusted(a, repo) and trusted(a, sub) for a in accts))

# 5. a worktree (.git is a file): the MAIN repo root is marked
wt = tmp / 'wt' / 'task-1'
wt.mkdir(parents=True)
(repo / '.git' / 'worktrees' / 'task-1').mkdir(parents=True)
(wt / '.git').write_text(f'gitdir: {repo / ".git" / "worktrees" / "task-1"}\n', encoding='utf-8')
start.trust_everywhere(str(wt), None, home=str(home), registry=NOREG)
check('break 5: worktree: main repo root and the worktree trusted', all(trusted(a, repo) and trusted(a, wt) for a in accts))

# 6. odd spellings: trailing backslash, lower-case drive letter
w = tmp / 'w-spelling'
w.mkdir()
spelled = str(w)[0].lower() + str(w)[1:] + '\\'
start.trust_everywhere(spelled, None, home=str(home), registry=NOREG)
check('break 6: trailing backslash + lower-case drive: the folder is trusted as claude keys it',
      all(trusted(a, w) for a in accts))

# 7. a relative -Folder: start.py sends the hub a full path (the server has its own cwd) and trusts that one
w = tmp / 'w-relative'
w.mkdir()
seen.clear()
work2 = w   # OldHub checks work2
cwd = os.getcwd()
os.chdir(tmp)
try:
    rc = run_main(['-Folder', 'w-relative'])
finally:
    os.chdir(cwd)
check('break 7: relative folder goes to the hub as a full path',
      rc == 0 and seen.get('body', {}).get('folder') == str(w), seen.get('body'))
check('break 7: and was trusted before the hub got it', seen.get('trusted_at_launch') == [True, True, True], seen)

# 8. no -Folder: the hub's default folder (or the card folder with -Card) is what gets marked
got = []
real_dirs = start.account_dirs


def fake_dirs(home=None, registry=None):
    return [accts[0]]


start.account_dirs = fake_dirs
import importlib.util  # noqa: E402
lspec = importlib.util.spec_from_file_location('l', HUB / 'launch.py')
lmod = importlib.util.module_from_spec(lspec)
lspec.loader.exec_module(lmod)
orig = lmod.trust_folder
calls = []
orig_spec = importlib.util.spec_from_file_location


def spy_spec(name, path, *a, **k):   # hand start.py a launch whose trust_folder only records
    s = orig_spec(name, path, *a, **k)
    if name == 'hub_launch_for_trust':
        real_exec = s.loader.exec_module

        def exec_module(m):
            real_exec(m)
            m.trust_folder = lambda cfg, folder: calls.append(folder) or 'already'
        s.loader.exec_module = exec_module
    return s


importlib.util.spec_from_file_location = spy_spec
try:
    start.trust_everywhere(None, None)
    start.trust_everywhere(None, '676')
finally:
    importlib.util.spec_from_file_location = orig_spec
    start.account_dirs = real_dirs
check('break 8: no -Folder marks the hub default; with -Card the card folder',
      calls == [lmod.DEFAULT_FOLDER, lmod.CARD_FOLDER], calls)

print(f'\n{"ALL PASS" if not fails else f"{fails} FAILED"}')
sys.exit(1 if fails else 0)
