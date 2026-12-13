"""Find a program in the folders of PATH, and nowhere else. Every lookup of the hub goes through here.
Not shutil.which, and no bare name to subprocess: on Windows both look in the current folder before PATH, and
shutil.which also tries every PATHEXT ending, so in the hub's folder it found the hub's own backlog.py as `backlog`
(WinError 193, 10 Dec 2026). A PATH entry that is not a full path is skipped: it too means the current folder."""
from __future__ import annotations

import os

ENDINGS = ('.com', '.exe', '.bat', '.cmd')   # what a bare name may end in on Windows; never .py


def which(*names: str, path: str | None = None) -> str | None:
    """The full path of the first of these programs in the first PATH folder that has one, else None. A name with no
    ending gets ENDINGS on Windows (an extensionless file there is a shell script, npm's `backlog`)."""
    path = os.environ.get('PATH', '') if path is None else path
    files = []
    for n in names:
        files += [n + e for e in ENDINGS] if os.name == 'nt' and not os.path.splitext(n)[1] else [n]
    for d in path.split(os.pathsep):
        d = d.strip('"')
        if os.path.isabs(d):
            for f in files:
                p = os.path.join(d, f)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    return p
    return None


def program(name: str) -> str:
    """which(name) for a command about to run: FileNotFoundError when PATH has none, never the bare name."""
    p = which(name)
    if not p:
        raise FileNotFoundError(f'{name} is not on PATH')
    return p
