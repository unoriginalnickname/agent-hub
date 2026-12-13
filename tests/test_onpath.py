"""No program is taken from the current folder. On Windows shutil.which, and CreateProcess for a bare name, look there
before PATH (and shutil.which tries every PATHEXT ending: the hub's backlog.py was run as `backlog`, 10 Dec 2026).
Every lookup of the hub goes through onpath.py: PATH folders only.
  py -3 F:/development/hub/tests/test_onpath.py
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import folderpick  # noqa: E402
import graytrace  # noqa: E402
import launch  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def put(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(b'')
    p.chmod(0o755)
    return p


def same(got, want):
    return bool(got) and os.path.normcase(str(got)) == os.path.normcase(str(want))


tmp = Path(tempfile.mkdtemp(prefix='hub-onpath-'))
trap, good = tmp / 'trap', tmp / 'good'
win = os.name == 'nt'
pwsh = put(good, 'pwsh.exe' if win else 'pwsh')
obsidian = put(good, 'obsidian.exe' if win else 'obsidian')
for n in ('pwsh.exe', 'pwsh.cmd', 'pwsh.py', 'pwsh', 'obsidian.exe', 'obsidian.py', 'obsidian.com', 'obsidian'):
    put(trap, n)

was_cwd, was_env = os.getcwd(), dict(os.environ)
try:
    os.chdir(trap)
    os.environ.pop('NoDefaultCurrentDirectoryInExePath', None)   # agent shells set it, Open hub.cmd does not
    os.environ['PATH'], os.environ['PATHEXT'] = str(good), '.COM;.EXE;.BAT;.CMD;.PY'
    os.environ['LOCALAPPDATA'] = str(tmp / 'none')   # no WindowsApps pwsh: launch.pwsh() has to look in PATH

    got = launch.pwsh()
    check('launch.pwsh() takes the one on PATH', same(got, pwsh), got)
    got = folderpick.shell()
    check('folderpick.shell() takes the one on PATH', same(got, pwsh), got)

    ran = []
    real_run = subprocess.run
    graytrace.subprocess.run = lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, '{}', '')
    try:
        graytrace.poll(1)
    finally:
        graytrace.subprocess.run = real_run
    check('graytrace.poll() runs pwsh by its full path from PATH', same(ran[0][0], pwsh), ran[0][0])

    import onpath  # noqa: E402
    check('which: the first PATH folder that has it', same(onpath.which('pwsh'), pwsh), onpath.which('pwsh'))
    check('which: only in the current folder = not found', onpath.which('nothing-here', 'pwsh.py') is None,
          onpath.which('nothing-here', 'pwsh.py'))
    for d in ('.', '', 'good'):
        os.environ['PATH'] = d
        check(f'which: PATH entry {d!r} is not a folder to look in', onpath.which('pwsh') is None, onpath.which('pwsh'))
    os.environ['PATH'] = f'"{good}"'
    check('which: a quoted PATH entry', same(onpath.which('pwsh'), pwsh), onpath.which('pwsh'))
    if win:
        put(tmp / 'py', 'tool.py')
        os.environ['PATH'] = str(tmp / 'py')
        check('which: a .py file is not a program', onpath.which('tool') is None, onpath.which('tool'))
    os.environ['PATH'] = str(tmp / 'none')
    try:
        got = onpath.program('pwsh')
    except FileNotFoundError as e:
        got = e
    check('program: not on PATH raises, never the bare name', isinstance(got, FileNotFoundError), got)

    os.environ['PATH'] = str(good)
    sys.path.insert(0, str(HUB / 'claude-plugins/obsidian-notes/skills/obsidian-notes/scripts'))
    import vault_lint  # noqa: E402
    got = vault_lint.on_path('obsidian')
    check('vault_lint (a plugin of its own) takes obsidian from PATH only', same(got, obsidian), got)
finally:
    os.chdir(was_cwd)
    os.environ.clear()
    os.environ.update(was_env)

# no new lookup that a file in the current folder could take over
import re  # noqa: E402
bare = re.compile(r"shutil\.which\(|\[\s*['\"](?:cmd|pwsh|powershell|git|claude|node|npm|py|python|taskkill|backlog)['\"]")
found = [f'{p.name}:{i}' for p in sorted(HUB.glob('*.py')) if p.name != 'onpath.py'
         for i, line in enumerate(p.read_text(encoding='utf-8').splitlines(), 1)
         if bare.search(line) and not line.lstrip().startswith('#') and 'Not shutil.which' not in line]
check('no shutil.which or bare program name in the hub', not found, found)

print('FAILED' if fails else 'OK', fails)
sys.exit(1 if fails else 0)
