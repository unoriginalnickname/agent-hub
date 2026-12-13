"""Every hub test, one command (TASK-774): runs each tests/test_*.py in its own process, one after the other, and ends
non-zero when one of them fails or hangs. fallout's tools/merge-task.py runs this on a card's merge into the hub repo.
  py -3 F:/development/hub/tests/run.py [-Log <file>] [name ...]     name = test_launch or launch; none = all
A full run also runs the tests outside tests/ listed in OUTSIDE (the vault lint test of the obsidian-notes plugin).
The agent tab's own variables (AGENT_TERM_TAB, AGENT_TERM_SERVER, HUB_CARD) are not passed on, so a run is the same from a
tab and from a plain shell. When app/dist is missing or older than the page's sources, it is built first, and a build
that fails makes the run red (TASK-785).
The page is the agent-control-panel repo, a Git submodule at app/ (one front end for the hub and its public demo). The hub
builds it in live mode (npm run build:live: no demo data, /api goes to this server) with the hub's own settings in
PAGE_ENV. A checkout without app/ gets it here (git submodule update --init; a run that cannot is red); npm install in app
is needed once.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
HUB = TESTS.parent
sys.path.insert(0, str(HUB))
import onpath  # noqa: E402

APP = HUB / 'app'
SOURCES = ('src', 'public', 'index.html', 'package.json', 'package-lock.json', 'vite.config.ts', 'tsconfig.json',
           '.env', '.env.live', '.env.live.local')  # in app/
PAGE_ENV = {'VITE_TITLE': 'Hub'}  # the hub's settings for the shared page (Vite takes VITE_* from the environment)
OUTSIDE = ('claude-plugins/obsidian-notes/skills/obsidian-notes/scripts/test_vault_lint.py',)  # a full run also runs these (TASK-779)
LIMIT = 600  # seconds per test file
OWN = ('AGENT_TERM_TAB', 'AGENT_TERM_SERVER', 'HUB_CARD')


def kill_tree(p):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(p.pid)], capture_output=True)
    p.kill()


def page_stale():
    """True when app/dist is missing or older than a source of it (a folder too: a deleted file changes it)."""
    built = APP / 'dist' / 'index.html'
    if not built.is_file():
        return (APP / 'src').is_dir()
    tops = [APP / n for n in SOURCES]
    files = [f for t in tops if t.exists() for f in (t, *t.rglob('*'))]
    return any(f.stat().st_mtime > built.stat().st_mtime for f in files)


def run_one(cmd, env, out, cwd=HUB):
    """Exit code of one command, its output in the open file `out`; None when it ran past LIMIT (then killed)."""
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        return p.wait(timeout=LIMIT)
    except subprocess.TimeoutExpired:
        kill_tree(p)
        p.wait()
        return None


def fetch_page(env, out):
    """Checks out the app/ submodule when this checkout has none yet (a new clone or worktree). False when app/ still has no
    sources afterwards: git refuses a folder that already has something in it, and an app/dist left there is an old page."""
    if (APP / 'src').is_dir() or not (HUB / '.gitmodules').is_file():
        return True
    out.write(b'=== git submodule update --init app\n')
    out.flush()
    run_one(['git', 'submodule', 'update', '--init', 'app'], env, out)
    out.seek(0, os.SEEK_END)
    return (APP / 'src').is_dir()


def build_page(env, out):
    """npm run build:live in app with PAGE_ENV, its output in `out`; True when the page was built."""
    out.write(b'=== app build\n')
    out.flush()
    try:
        code = run_one([onpath.program('npm'), 'run', 'build:live'], {**env, **PAGE_ENV}, out, APP)
    except OSError as e:
        code = str(e)
    out.seek(0, os.SEEK_END)
    out.write(f'=== app build exit {code}\n'.encode())
    out.flush()
    print(f"{'PASS' if code == 0 else 'FAIL'} app build (npm run build:live in app{'' if code == 0 else f', exit {code}'})",
          flush=True)
    return code == 0


def main(argv):
    log = HUB / 'cache' / 'tests.log'
    if '-Log' in argv:
        i = argv.index('-Log')
        log = Path(argv[i + 1]).resolve()
        argv = argv[:i] + argv[i + 2:]
    names = ['test_' + a.removeprefix('test_').removesuffix('.py') + '.py' for a in argv]
    files = [TESTS / n for n in names] if names else sorted(TESTS.glob('test_*.py')) + [HUB / e for e in OUTSIDE if (HUB / e).is_file()]
    missing = [f.name for f in files if not f.is_file()]
    if missing or not files:
        print(f"no such test: {', '.join(missing) or '(tests folder is empty)'}")
        return 2
    env = {k: v for k, v in os.environ.items() if k.upper() not in OWN}
    env['PYTHONIOENCODING'] = 'utf-8'
    log.parent.mkdir(parents=True, exist_ok=True)
    bad = []
    broken = False
    with open(log, 'wb') as out:
        fetched = fetch_page(env, out)
        if not fetched:
            print('FAIL app checkout (app/ has no sources; empty the folder, then: git submodule update --init app)', flush=True)
        if page_stale():
            broken = not build_page(env, out)
        for f in files:
            out.write(f'=== {f.name}\n'.encode())
            out.flush()
            t0 = time.time()
            code = run_one([sys.executable, str(f)], env, out)
            end = f'timed out after {LIMIT} s' if code is None else f'exit {code}'
            out.seek(0, os.SEEK_END)
            out.write(f'=== {f.name} {end}\n'.encode())
            out.flush()
            print(f"{'PASS' if code == 0 else 'FAIL'} {f.name} ({time.time() - t0:.0f} s{'' if code == 0 else ', ' + end})",
                  flush=True)
            if code != 0:
                bad.append(f.name)
    if broken:
        print('note: the page did not build (the log has why; a new checkout needs: cd app; npm install)')
    passed = len(files) - len(bad)
    bad = ([] if fetched else ['app checkout']) + (['app build'] if broken else []) + bad
    print(f"{len(files)} hub test file(s), {passed} passed"
          + (f", FAILED: {', '.join(bad)}" if bad else '') + f'  (log {log})')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
