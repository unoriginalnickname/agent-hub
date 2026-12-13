"""The commit this repo pins for app/ is on the page repo's origin/main. A pointer to a commit that was never pushed, or that
only a side branch holds, checks out here and nowhere else: a new clone or worktree of the hub gets no page.
First the check against temporary repos on disk, then against this checkout (which fetches app/'s origin; offline, the
origin/main it already knows is used).
  py -3 F:/development/hub/tests/test_app_pointer.py
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
fails = 0

# git: no repository inherited from the caller, and never a prompt for a password
env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never')


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def git(cwd, *args, env=env):
    return subprocess.run(['git', *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=120)


def pointer_problem(repo, env=env):
    """None when the commit that `repo` has staged for app/ is on origin/main of app/; else what is wrong."""
    staged = git(repo, 'ls-files', '--stage', '--', 'app', env=env).stdout.split()
    if staged[:1] != ['160000']:
        return 'app is not a submodule pointer in this repo'
    sha, app = staged[1], repo / 'app'
    if not (app / '.git').exists():
        return 'app/ is not checked out (git submodule update --init app)'
    fetched = git(app, 'fetch', '-q', 'origin', 'main', env=env)
    if git(app, 'merge-base', '--is-ancestor', sha, 'origin/main', env=env).returncode == 0:
        return None
    why = f'app is pinned at {sha[:7]}, which is not on origin/main of the page repo: push it there, or pin one that is'
    if fetched.returncode != 0:
        why += f' (and fetching failed: {fetched.stderr.strip()})'
    return why


def self_test(tmp):
    """The check on a hub of its own, its page repo and the origin of that."""
    own = dict(env, GIT_CONFIG_COUNT='3', GIT_CONFIG_KEY_0='protocol.file.allow', GIT_CONFIG_VALUE_0='always',
               GIT_CONFIG_KEY_1='user.name', GIT_CONFIG_VALUE_1='test',
               GIT_CONFIG_KEY_2='user.email', GIT_CONFIG_VALUE_2='test@example.invalid')

    def run(cwd, *args):
        r = git(cwd, *args, env=own)
        assert r.returncode == 0, (args, r.stderr)
        return r.stdout.strip()

    def commit(repo, text):
        (repo / 'page.txt').write_text(text, encoding='utf-8')
        run(repo, 'add', 'page.txt')
        run(repo, 'commit', '-qm', text)

    run(tmp, 'init', '-q', '--bare', '-b', 'main', 'origin')
    run(tmp, 'clone', '-q', 'origin', 'seed')
    commit(tmp / 'seed', 'one')
    run(tmp / 'seed', 'push', '-q', 'origin', 'HEAD:main')
    run(tmp, 'init', '-q', 'hub')
    hub, app = tmp / 'hub', tmp / 'hub' / 'app'
    run(hub, 'submodule', '-q', 'add', '../origin', 'app')

    check('a pointer to a commit of origin/main passes', pointer_problem(hub, own) is None, pointer_problem(hub, own))

    commit(app, 'not pushed')
    run(hub, 'add', 'app')
    why = pointer_problem(hub, own)
    check('a commit that was never pushed is named', why is not None and run(app, 'rev-parse', '--short=7', 'HEAD') in why, why)

    run(app, 'push', '-q', 'origin', 'HEAD:refs/heads/side')
    check('pushed to a side branch only: still refused', pointer_problem(hub, own) is not None)

    run(app, 'push', '-q', 'origin', 'HEAD:main')
    run(app, 'update-ref', 'refs/remotes/origin/main', 'HEAD~1')  # as if pushed from another clone
    check('pushed from elsewhere: found after the fetch', pointer_problem(hub, own) is None, pointer_problem(hub, own))

    run(app, 'remote', 'set-url', 'origin', str(tmp / 'gone'))
    check('offline, a commit of the known origin/main passes', pointer_problem(hub, own) is None, pointer_problem(hub, own))
    commit(app, 'offline')
    run(hub, 'add', 'app')
    why = pointer_problem(hub, own)
    check('offline, an unknown one is refused and the failed fetch is said', why is not None and 'fetching failed' in why, why)


def forced(remove, path, _):
    os.chmod(path, stat.S_IWRITE)  # git's object files are read-only, which Windows does not delete
    remove(path)


tmp = Path(tempfile.mkdtemp(prefix='hub-pointer-'))
try:
    self_test(tmp)
finally:
    shutil.rmtree(tmp, onexc=forced)
why = pointer_problem(HUB)
check("this checkout's app pointer is on origin/main", why is None, why)
print('FAILED' if fails else 'all passed')
sys.exit(1 if fails else 0)
