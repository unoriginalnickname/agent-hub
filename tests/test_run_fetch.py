"""tests/run.py checks out the app/ submodule in a new clone or worktree; when git cannot, because app/ already holds
something, the run is red instead of testing whatever old page lies there.
Temporary repos on disk with a copy of run.py and a fake npm first on PATH; nothing is fetched from anywhere.
  py -3 F:/development/hub/tests/test_run_fetch.py
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix='hub-fetch-'))
fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


# the fake npm: "builds" app/dist/index.html
fake = write(tmp / 'bin' / 'npm.py', "from pathlib import Path\nPath('dist').mkdir(exist_ok=True)\n"
             "Path('dist/index.html').write_text('built')\n")
if os.name == 'nt':
    write(tmp / 'bin' / 'npm.cmd', f'@"{sys.executable}" "{fake}" %*\n')
else:
    write(tmp / 'bin' / 'npm', f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n').chmod(0o755)

# git: no repository inherited from the caller, and a submodule may be cloned from a folder
env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
env.update(PATH=str(tmp / 'bin') + os.pathsep + env.get('PATH', ''),
           GIT_CONFIG_COUNT='3', GIT_CONFIG_KEY_0='protocol.file.allow', GIT_CONFIG_VALUE_0='always',
           GIT_CONFIG_KEY_1='user.name', GIT_CONFIG_VALUE_1='test',
           GIT_CONFIG_KEY_2='user.email', GIT_CONFIG_VALUE_2='test@example.invalid')


def git(cwd, *args):
    subprocess.run(['git', *args], cwd=cwd, env=env, check=True, capture_output=True)


page = tmp / 'page'
write(page / 'src' / 'main.ts', 'one')
git(tmp, 'init', '-q', 'page')
git(page, 'add', '.')
git(page, 'commit', '-qm', 'page')

hub = tmp / 'hub'
write(hub / 'onpath.py', (HUB / 'onpath.py').read_text(encoding='utf-8'))
write(hub / 'tests' / 'run.py', (HUB / 'tests' / 'run.py').read_text(encoding='utf-8'))
write(hub / 'tests' / 'test_nothing.py', '')
git(tmp, 'init', '-q', 'hub')
git(hub, 'submodule', '-q', 'add', '../page', 'app')
git(hub, 'add', '.')
git(hub, 'commit', '-qm', 'hub')


def clone(name):
    git(tmp, 'clone', '-q', 'hub', name)
    return tmp / name


def run(checkout):
    r = subprocess.run([sys.executable, str(checkout / 'tests' / 'run.py')], env=env, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=120)
    log = (checkout / 'cache' / 'tests.log').read_text(encoding='utf-8', errors='replace')
    return r.returncode, r.stdout + r.stderr, log


new = clone('new')
code, out, log = run(new)
check('a new clone: app/ is checked out and the run is green',
      code == 0 and (new / 'app' / 'src' / 'main.ts').is_file() and 'git submodule update --init app' in log, (code, out, log))
code, out, log = run(new)
check('a checkout that has app/: git is not run again', code == 0 and 'submodule update' not in log, (code, out, log))

used = clone('used')
left = write(used / 'app' / 'dist' / 'index.html', 'an old page')
code, out, log = run(used)
check('app/ not empty and no sources: the run is red and says so',
      code == 1 and 'FAIL app checkout' in out and 'FAILED: app checkout' in out, (code, out))
check("git's reason is in the log", 'not an empty directory' in log, log)
check('what was in app/ is left alone', left.read_text() == 'an old page')


def forced(remove, path, _):
    os.chmod(path, stat.S_IWRITE)  # git's object files are read-only, which Windows does not delete
    remove(path)


shutil.rmtree(tmp, onexc=forced)
print('FAILED' if fails else 'all passed')
sys.exit(1 if fails else 0)
