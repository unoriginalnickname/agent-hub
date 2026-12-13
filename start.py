"""Start an agent through the hub from inside an agent terminal tab: the new tab opens UNDER the tab that ran this
(its AGENT_TERM_TAB / AGENT_TERM_SERVER go along as the parent), with the orbit line in the hub's agent list.
Owner 4 Dec 2026: "always make it start like the way i want" -- agents start agents with this, never a bare POST.

  py -3 F:/development/hub/start.py [-Folder F:/development] [-Profile worker] [-Account account2]
                                    [-Model sonnet|opus|haiku] [-Effort low|medium|high]
                                    [-Card 676] [-Kind work|review|continue] [-Message "first message"] [-Port 8765]
  py -3 F:/development/hub/start.py -Relay -Message "the job, and where the Next notes are" [the options above]

-Relay (TASK-706): an agent at its context limit starts the agent that TAKES ITS PLACE. One command: the successor is
started, then this tab is reported handed off to it (agent_report.py -Handoff), so the terminal app moves it under this
tab's own parent, at the same level, and tells that parent. It is not a level deeper or one more child, so the 1.9
limits do not apply, however long the chain gets; a tab gets one successor. The finish block of every hub start gives
the agent its own -Relay command (launch.with_finish).

Every option is optional: the hub picks the recommended account, F:/development (the Fallout project with a card).
Size the agent to its job (owner 4 Dec 2026: "conserve tokens"; rubric: fallout docs/RECIPES.md "Queue labels"): with
neither -Profile nor -Model it starts as the worker profile (sonnet, medium); -Profile deep = opus, high; -Model /
-Effort replace the profile's. A job that reads big docs or runs long: -Profile worker-long / deep-long (same model,
the context meter hands off at 550k instead of 130k-200k; owner 5 Dec 2026), passed on by -Relay. Run outside a terminal tab it starts a top-level agent and says so. Prints the hub's
answer as JSON.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

AGENT_TERM = Path(os.environ.get('HUB_AGENT_TERM') or 'F:/development/tools/agent_term.py')   # as launch.py
MAX_LEVEL = 2      # AGENT-TABS-SPEC 1.9 (decided, owner 4 Dec 2026): child and grandchild below a top-level agent
MAX_RUNNING = 5    # running children per parent


def agent_term():
    """The agent_term module (AGENT_TERM), loaded from its file."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('agent_term', AGENT_TERM)
    at = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(at)
    return at


def refused(tab, server, relay=False):
    """Why a start from tab `tab` (of agent_term server `server`) is past the limits (1.9), or '' when it is not, or
    when agent_term cannot say (the hub start then goes on as before). Running = open and not finished.
    relay: the new agent takes this tab's place (-Relay), so no depth or child limit; only a tab that handed off already
    is refused (one successor)."""
    try:
        at = agent_term()
        st = at._state() or {}
        if server != f"{st.get('port')}:{st.get('pid')}" or not at.running():
            return ''
        tabs = {str(t['id']): t for t in at._call('/api/tabs', timeout=3)}
    except Exception:   # noqa: BLE001 - no answer: no limit check, never a reason to refuse
        return ''
    if relay:
        if tabs.get(tab, {}).get('state') == 'handed-off':
            return (f'refused: tab {tab} has handed off already: one agent takes its place. Start nothing more; end '
                    f'your turn.')
        return ''
    level, p, seen = 0, str(tabs.get(tab, {}).get('parent') or ''), set()
    while p and p not in seen:   # this tab's level below the top (0 = top level); a dropped ancestor still counts
        seen.add(p)
        level += 1
        p = str(tabs.get(p, {}).get('parent') or '')
    if level + 1 > MAX_LEVEL:
        return (f'refused: this agent (tab {tab}) is at level {level} below a top-level agent; a child of it would be '
                f'level {level + 1}, and at most {MAX_LEVEL} levels are allowed (AGENT-TABS-SPEC 1.9). Do the work '
                f'yourself, or report back and let your parent start it. (The agent that takes your place at your '
                f'context limit is not a level deeper: start it with -Relay.)')
    running = [t['id'] for t in tabs.values() if str(t.get('parent') or '') == tab and t.get('alive')
               and (t.get('state') or 'running') in ('running', 'waiting')]
    if len(running) >= MAX_RUNNING:
        return (f'refused: tab {tab} already has {len(running)} running children (tabs {", ".join(running)}); at most '
                f'{MAX_RUNNING} (AGENT-TABS-SPEC 1.9). Wait for a report, or close one: '
                f'py -3 {AGENT_TERM} close -Id <n>')
    return ''


def hand_off(tab, server, successor):
    """Tell the terminal app that tab `tab` handed off to tab `successor` (which it just started): it moves the
    successor into this tab's place and tells this tab's parent (TASK-706). '' when done, else why not."""
    try:
        agent_term()._call('/api/report', {'id': tab, 'server': server, 'event': 'handoff', 'text': '',
                                           'next': successor}, timeout=10)
    except urllib.error.HTTPError as e:
        return e.read().decode(errors='replace') or str(e)
    except Exception as e:   # noqa: BLE001 - the successor runs: say why, never a traceback
        return str(e)
    return ''


def account_dirs(home=None, registry=None) -> list[Path]:
    """Every account config folder a hub tab may get: the slot folders of accounts.json (where the hub picks from) and,
    in case the registry cannot be read or misses one, every ~/.claude-account* folder. Never the everyday ~/.claude."""
    dirs = []
    try:
        reg = json.loads(Path(registry or Path(__file__).with_name('accounts.json')).read_text(encoding='utf-8'))
        dirs += [Path(s['folder']) for s in reg.get('slots', []) if isinstance(s, dict) and s.get('folder')]
    except (OSError, ValueError, AttributeError):
        pass
    dirs += [d for d in Path(home or Path.home()).glob('.claude-account*') if d.is_dir()]
    seen, out = set(), []
    for d in dirs:
        k = os.path.normcase(os.path.abspath(d))
        if k not in seen and d.is_dir():
            seen.add(k)
            out.append(d)
    return out


def trust_everywhere(folder, card, home=None, registry=None) -> list[str]:
    """Mark the start folder trusted on every account BEFORE the hub is asked, so the new tab never sits at "trust this
    folder?" even when the running hub server is older than launch.trust_folder (hub 2b8b3a7; owner 4 Dec 2026, Ember
    tab 2: "the 1000th time ... FIX IT NOW"). The hub picks the account later, so all are marked; trusting a folder of
    ours on an account of ours is harmless. Returns the lines worth printing (anything but marked/already)."""
    import importlib.util
    try:
        spec = importlib.util.spec_from_file_location('hub_launch_for_trust', Path(__file__).with_name('launch.py'))
        launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launch)
    except Exception as e:  # noqa: BLE001 - the hub still marks it on its side
        return [f'trust: could not load launch.py: {e}']
    folder = folder or (launch.CARD_FOLDER if card is not None else launch.DEFAULT_FOLDER)
    out = []
    for d in account_dirs(home, registry):
        r = launch.trust_folder(str(d), folder)
        if r not in ('marked', 'already'):
            out.append(f'trust {d}: {r}')
    return out


def writer_refusal(folder, kind, relay, tabs=None, card=None, log=None):
    """TASK-711: why a work start (in card worktree `folder`, or of `card` in the Fallout root) is refused (a live agent
    works there), or ''. The check is tools\\writer_check.py (one function for every starter), the same one the hub's
    launch.launch runs; this early call answers in the caller's tab even when the running hub server is older. A
    missing check never blocks."""
    wc = _writer_check()
    if not wc or not (folder or card not in (None, '')):
        return ''
    return wc.refusal(folder, kind or 'work', relay, tabs, card, log or Path(__file__).with_name('launch.log'))


def _writer_check():
    import importlib.util
    p = Path(os.environ.get('WRITER_CHECK_PY') or AGENT_TERM.with_name('writer_check.py'))
    try:
        spec = importlib.util.spec_from_file_location('writer_check_hub', p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    except Exception:   # noqa: BLE001 - a missing check never blocks a start
        return None


def main(argv=None, tabs=None, log=None):   # tabs, log: a fake tab list and launch.log (TASK-711 tests)
    p = argparse.ArgumentParser(prefix_chars='-', description=__doc__.split('\n\n')[0])
    for flag in ('Folder', 'Profile', 'Account', 'Model', 'Effort', 'Card', 'Kind', 'Message'):
        p.add_argument('-' + flag)
    p.add_argument('-Port', type=int, default=8765)
    p.add_argument('-Relay', action='store_true', help='the new agent takes this tab\'s place (at its context limit)')
    a = p.parse_args(argv)
    if a.Folder:   # the hub server has its own cwd: a relative folder means here, so it goes over as a full path
        a.Folder = os.path.abspath(a.Folder)
    if not a.Profile and not a.Model:   # an agent started by an agent is a worker unless it is asked to be more
        a.Profile = 'worker'
    body = {k.lower(): v for k, v in vars(a).items() if k != 'Port' and v is not None and v is not False}
    tab, server = os.environ.get('AGENT_TERM_TAB', ''), os.environ.get('AGENT_TERM_SERVER', '')
    if a.Relay and not (tab and server):
        print('refused: -Relay hands the place of an agent terminal tab to the next agent; this is not run in a tab',
              file=sys.stderr)
        return 1
    if a.Relay and not (a.Message or '').strip():
        print('refused: -Relay needs -Message: the job, and where your Next notes are (the next agent starts empty)',
              file=sys.stderr)
        return 1
    why = writer_refusal(a.Folder, a.Kind, a.Relay, tabs, a.Card, log)
    if why:
        print(why, file=sys.stderr)
        return 1
    if tab and server:
        why = refused(tab, server, a.Relay)
        if why:
            print(why, file=sys.stderr)
            return 1
        body.update(parent=tab, parent_server=server)
    else:
        print('not inside an agent terminal tab: the new agent starts at the top level', file=sys.stderr)
    for line in trust_everywhere(a.Folder, a.Card):
        print(line, file=sys.stderr)
    req = urllib.request.Request(f'http://127.0.0.1:{a.Port}/api/launch', data=json.dumps(body).encode(),
                                 method='POST', headers={'Content-Type': 'application/json'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as r:
            answer = r.read().decode()
            print(answer, flush=True)
    except urllib.error.HTTPError as e:
        print(e.read().decode(), file=sys.stderr)
        return 1
    except OSError as e:
        print(f'the hub does not answer on port {a.Port}: {e} (start it: py -3 F:/development/hub/server.py -NoOpen)',
              file=sys.stderr)
        return 1
    if not a.Relay:
        return 0
    try:
        new = str(json.loads(answer)['tab'])
    except (ValueError, KeyError, TypeError):
        print('the hub named no tab for the next agent: no hand-off reported', file=sys.stderr)
        return 1
    why = hand_off(tab, server, new)
    if why:
        report = str(AGENT_TERM.parent / 'agent_report.py').replace('\\', '/')
        print(f'the next agent runs in tab {new}, but your hand-off to it was not reported: {why}\n'
              f'Run: py -3 {report} -Handoff {new}', file=sys.stderr)
        return 1
    print(f'handed off: tab {new} takes your place. Start nothing more; end your turn with your hand-off line.',
          file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
