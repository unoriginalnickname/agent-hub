"""Long-context agents (owner 5 Dec 2026: "if the job requires a higher context window, we can allow it instead of it
just handing off all the time"). The window on these accounts is already 1M for plain sonnet / opus (checked with
claude -p "/context" on account1-3); the early hand-offs came from the context meter's 150k / 200k lines. So a long job
starts on the worker-long / deep-long profile: the same model and effort, plus env AGENT_CONTEXT=long, which the meter
(fallout tools\\context-meter.py) reads to move its hand-off to 550k / 600k. The relay passes the profile on.
  py -3 F:/development/hub/tests/test_long_context.py
"""
import json
import sys
import tempfile
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HUB))
import launch  # noqa: E402

fails = 0


def check(name, ok, got=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  got: {got}'))
    fails += 0 if ok else 1


def after(args, flag):
    return [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]


pr = launch.load_profiles()
by = {p['id']: p for p in pr['profiles']}
for long_id, short_id, model, effort in (('worker-long', 'worker', 'sonnet', 'medium'), ('deep-long', 'deep', 'opus', 'high')):
    p = by.get(long_id)
    check(f'profiles.json: {long_id} exists', p is not None, list(by))
    if not p:
        continue
    args = launch.claude_args(p, HUB)
    check(f'{long_id}: same model / effort / tools as {short_id}',
          after(args, '--model') == [model] and after(args, '--effort') == [effort]
          and after(args, '--tools') == after(launch.claude_args(by[short_id], HUB), '--tools'), args)
    check(f'{long_id}: env AGENT_CONTEXT=long (the context meter reads it) and compaction at 150k', p.get('env') == {'AGENT_CONTEXT': 'long', 'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '150000'},
          p.get('env'))   # compaction at 150k: owner 6 Dec
    check(f'{short_id}: no AGENT_CONTEXT (short stays the default)', 'AGENT_CONTEXT' not in (by[short_id].get('env') or {}),
          by[short_id].get('env'))

# the env reaches the session the tab starts (build -> session_env)
with tempfile.TemporaryDirectory() as d:
    tmp = Path(d)
    (tmp / 'a1').mkdir()
    st = {'slots': [{'id': 'account1', 'label': 'A1', 'folder': str(tmp / 'a1'), 'login_state': 'ok'}]}
    try:
        b = launch.build({'profile': 'worker-long', 'folder': str(tmp), 'account': 'account1'}, st, run_dir=tmp / 'run')
        check('build worker-long: the session env has AGENT_CONTEXT=long', b['env'].get('AGENT_CONTEXT') == 'long',
              {k: v for k, v in b['env'].items() if 'AGENT' in k})
        rc = launch.relay_command(b['folder'], b['profile'])
        check('relay command of a worker-long agent starts a worker-long successor', '-Profile worker-long' in rc, rc)
    except launch.LaunchError as e:
        check('build worker-long', False, e)
    b = launch.build({'profile': 'worker', 'folder': str(tmp), 'account': 'account1'}, st, run_dir=tmp / 'run')
    check('build worker: no AGENT_CONTEXT in the session env', 'AGENT_CONTEXT' not in b['env'], b['env'].get('AGENT_CONTEXT'))

# the finish block says when to hand over, concretely (was only "If your context gets high")
msg = launch.with_finish('do the job', 'n', launch.relay_command('F:/development', 'worker'))
check('finish: hand over only when the context meter or Claude Code says so, never early',
      'context meter' in msg and 'never early' in msg and 'If your context gets high' not in msg, msg)
check('finish: still ends with the relay command and the hand-off line',
      'start.py -Relay' in msg and msg.endswith('HANDOFF: context limit'), msg[-200:])

print(f'long context tests: {fails} failed')
sys.exit(1 if fails else 0)
