"""TASK-785: tests/run.py builds the hub page (npm run build:live in app, VITE_TITLE=Hub) before the tests when app/dist is missing or older
than its sources, so a merged checkout is tested with the merged page; a build that fails makes the run red.
A temp hub with a copy of run.py and a fake npm first on PATH; nothing here is built for real.
  py -3 F:/development/hub/tests/test_run_build.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix='hub-run-'))
fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


hub = tmp / 'hub'
write(hub / 'onpath.py', (HUB / 'onpath.py').read_text(encoding='utf-8'))
write(hub / 'tests' / 'run.py', (HUB / 'tests' / 'run.py').read_text(encoding='utf-8'))
write(hub / 'tests' / 'test_page.py',
      "from pathlib import Path\nassert (Path('app/dist/index.html').read_text() == 'built')\n")
src = write(hub / 'app' / 'src' / 'parts' / 'App.jsx', 'one')
# the fake npm: notes each call; builds app/dist/index.html unless the file 'broken' is there
fake = write(tmp / 'bin' / 'npm.py', f"""import os
import sys
from pathlib import Path
with open({str(tmp / 'calls')!r}, 'a') as f:
    f.write(' '.join(sys.argv[1:]) + ' in ' + Path.cwd().name + ' title ' + os.environ.get('VITE_TITLE', '-') + '\\n')
if Path({str(tmp / 'broken')!r}).exists():
    print('error: the page does not compile')
    sys.exit(1)
Path('dist').mkdir(exist_ok=True)
Path('dist/index.html').write_text('built')
""")
if os.name == 'nt':
    write(tmp / 'bin' / 'npm.cmd', f'@"{sys.executable}" "{fake}" %*\n')
else:
    write(tmp / 'bin' / 'npm', f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n').chmod(0o755)
env = dict(os.environ, PATH=str(tmp / 'bin') + os.pathsep + os.environ.get('PATH', ''))


def run():
    r = subprocess.run([sys.executable, str(hub / 'tests' / 'run.py')], env=env, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=120)
    calls = (tmp / 'calls').read_text().splitlines() if (tmp / 'calls').exists() else []
    return r.returncode, r.stdout + r.stderr, calls


code, out, calls = run()
check('no app/dist: it is built live in app, with the hub title, before the tests',
      code == 0 and calls == ['run build:live in app title Hub'], (code, calls, out))
code, out, calls = run()
check('app/dist newer than the sources: not built again', code == 0 and len(calls) == 1, (code, calls, out))
later = time.time() + 60
os.utime(src, (later, later))
code, out, calls = run()
check('a source newer than app/dist: built again', code == 0 and len(calls) == 2, (code, calls, out))
(tmp / 'broken').write_text('')
code, out, calls = run()
log = (hub / 'cache' / 'tests.log').read_text(encoding='utf-8', errors='replace')
check('a build that fails makes the run red, though the tests pass on the old page',
      code == 1 and 'PASS test_page.py' in out and 'FAILED: app build' in out, (code, out))
check('the build error is in the log', 'does not compile' in log, log)

# TASK-779: the vault lint test lives outside tests/, a full run still runs it (a named run does not)
lint = write(hub / 'claude-plugins' / 'obsidian-notes' / 'skills' / 'obsidian-notes' / 'scripts' / 'test_vault_lint.py',
             'raise SystemExit(3)\n')
(tmp / 'broken').unlink()
code, out, calls = run()
check('a full run also runs the vault lint test, and its failure makes the run red',
      code == 1 and 'FAIL test_vault_lint.py' in out and 'FAILED: test_vault_lint.py' in out, (code, out))
lint.write_text('', encoding='utf-8')
code, out, calls = run()
check('a green vault lint test: the run is green and counts it', code == 0 and 'PASS test_vault_lint.py' in out
      and '2 hub test file(s), 2 passed' in out, (code, out))
r = subprocess.run([sys.executable, str(hub / 'tests' / 'run.py'), 'page'], env=env, capture_output=True, text=True,
                   encoding='utf-8', errors='replace', timeout=120)
check('a named run runs only the named test', r.returncode == 0 and 'test_vault_lint' not in r.stdout, r.stdout)

shutil.rmtree(tmp, ignore_errors=True)
print('FAILED' if fails else 'all passed')
sys.exit(1 if fails else 0)
