"""A STANDING role (the orchestrator; owner 5 Dec 2026: "have an orchestrator continue working ... picking up tasks")
never finishes: its first message carries its own ending rules under the STANDING marker and no -Done. The hub's
standard finish block (TASK-690: "when you are done, run agent_report.py -Done") must never be added to it, also not
on a relay, or the successor reports -Done and the terminal app closes its tab: no orchestrator runs any more (5 Dec).
  py -3 tests/test_standing_role.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import launch  # noqa: E402

fails = 0


def check(name, ok, detail=''):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  [{detail}]'))
    fails += 0 if ok else 1


relay_cmd = launch.relay_command('F:/development', 'lean', 'opus', 'high')
standing = (f'{launch.STANDING}\nYou are the ORCHESTRATOR. NEVER run agent_report.py -Done. Near your context limit '
            'run hub start.py -Relay with this same message.')
for relay in (False, True):
    got = launch.with_finish(standing, 'development · 07:00', relay_cmd, relay)
    check(f'standing message kept word for word (relay={relay})', got == standing, got[-200:])
    check(f'no -Done finish block added (relay={relay})', 'Finish (added by the hub start)' not in got)

plain = 'Fix card 7.'
got = launch.with_finish(plain, 'x · 07:00', relay_cmd, True)
check('a plain relay still gets its finish block', 'Finish (added by the hub start)' in got and relay_cmd in got)
got = launch.with_finish('Report with agent_report.py when done.', 'x · 07:00', relay_cmd, True)
check('a relay mentioning agent_report.py (not standing) still gets its own block', relay_cmd in got)

msg = Path(r'F:/development/tools/orchestrator/orchestrator-message.md')
if msg.exists():
    text = msg.read_text(encoding='utf-8')
    check('the real orchestrator message is standing', launch.STANDING in text)
    check('the real orchestrator message never asks for -Done',
          '-Done' not in text.replace('NEVER run agent_report.py -Done', '').replace(launch.STANDING, ''))

print('ALL PASS' if not fails else f'{fails} FAILED')
sys.exit(1 if fails else 0)
