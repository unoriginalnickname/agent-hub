# Hub

A local web page for running several Claude Code agents side by side: start them, watch their terminals, see which
account has usage left, and follow the cards they work on. This is the server (Python, standard library); the page is
[agent-control-panel](https://github.com/unoriginalnickname/agent-control-panel) (React, TypeScript), pulled in as the
`app/` submodule.

This is a snapshot of a personal tool I run daily on Windows, not a product. It expects my own folder layout
(`F:/development/...`) and helper tools that are not in this repository. To try the page without any of that, clone
agent-control-panel and run its demo. `accounts.json` holds invented accounts.

Built by Adam Matthews, solo, with AI coding agents. Licence: [MIT](LICENSE); `claude-plugins/obsidian-notes` is by
Mark Rogers, under its own MIT licence.

## Running it

`py -3 server.py` serves the hub on http://127.0.0.1:8765 (`-NoOpen` serves only, `-Port <n>` another port).
The page is the React app in `app/`: a git submodule of the agent-control-panel repo, the one source of the page
(its public demo is the same code with a mock API). The hub builds it live (`npm run build:live`, no demo layer)
with its own title (`VITE_TITLE=Hub`, set by tests/run.py).

Every test: `py -3 tests/run.py` (ends non-zero when one fails; log `cache/tests.log`; a few names run only those:
`py -3 tests/run.py server launch`). Merging a card into the hub runs the same command, so a red test leaves the card
In Progress with the run on it (TASK-774). The run builds the page first when `app/dist` is missing or older than
its sources (a new worktree needs `cd app; npm install` once; the run fetches the submodule itself); a build that fails makes the run red.

## The Backlog tab

The real Backlog.md board (`backlog browser` on `F:/development/fallout`, port 6420) in a frame, with the hub's card and
spend numbers in a sidebar beside it. The server starts the board when nothing serves that folder on the port and starts
it again when it dies or hangs (`board.py`, `GET /api/board`, output in `cache/board.log`). It uses one already running
and leaves it running when the hub stops.

## An agent starts an agent

From inside an agent terminal tab, start agents with `py -3 F:/development/hub/start.py [-Folder ..] [-Profile ..]
[-Account ..] [-Card n] [-Message ..]`, never a bare POST: it sends the tab's `AGENT_TERM_TAB` / `AGENT_TERM_SERVER` as
`parent` / `parent_server` to `/api/launch`, so the new agent sits under its starter in the agent list with the orbit
line. The page's Start button sends no parent (a top-level agent).

Leave `-Account` out: the hub picks. New work needs an account with 5% left; work already running (a relay, a
handoff, an agent for a card In Progress or Awaiting Review) may use the last few percent, down to 1% in both the
5 hours and the week. When no account has room the start answers `HELD: ..` with what is held and until when, and
the hub lists it in `needs_you` of `/api/state` (TASK-720; the page has no Needs you section).

An agent at its context limit hands its place to the next one with `start.py -Relay -Message ".."` (TASK-706): one
command that starts the successor and reports the hand-off, so it takes the same parent and level. The depth and
child limits do not apply to it, for a chain of any length; a tab gets one successor. The finish block that every
start adds to the first message gives the agent its exact command.

Size the agent to its job (owner, 4 Dec 2026: conserve tokens): `-Model` / `-Effort` override the profile. With neither
`-Profile` nor `-Model`, an agent started this way is a `worker` (sonnet / medium, `profiles.json`); pass
`-Profile deep` (opus / high) only for new mechanisms or shared code. The Start button keeps `lean` (account default).

## Plug a tool into the hub (TASK-656)

A tool that has its own local page gets its own hub tab from one file, `plugins/<id>.json`. No hub code changes,
no restart: the hub reads the folder every few seconds. A tool needs to know nothing about the hub; one that wants to
talk to it loads the hub's connector (below).

```json
{
  "name": "Agent terminals",
  "page": "http://127.0.0.1:{port}/?t={token}",
  "state": "F:/development/fallout/out/agent-term/server.json",
  "alive": "http://127.0.0.1:{port}/api/ping",
  "alive_match": {"app": "agent_term"},
  "start": "py -3 F:/development/tools/agent_term.py show",
  "order": 1,
  "place": "agents",
  "uses": ["accounts", "shown"],
  "gives": ["open", "sheet"]
}
```

- `name`, `page`, `start` are required. `page` and `alive` must be on 127.0.0.1 or localhost.
- `state` (optional): a JSON file the tool writes itself. Its fields fill the `{field}` placeholders in `page` and `alive`.
- `alive` (optional, defaults to `page`): the tool is running when this answers 200. `alive_match` (optional) is
  checked against the JSON answer.
- When the tool is not running, its tab shows "not running" and the `start` command. The hub never starts anything.
- To remove a tool, delete its file.
- `place` (optional): `"agents"` makes the tool the Agents tab's workspace (the terminal) instead of its own tab.
- `uses` / `gives` (optional): what the hub sends the page (`accounts`, `theme`, `shown`) and what the page may ask
  (`sheet` = open the Start sheet, `tab` = show a tab, `needs` = Needs you items, `open` = which agent tab is open).
  The page loads `<hub origin>/connector.js` (its origin from `document.referrer`), then `hub.on('accounts', fn)`,
  `hub.send('open', {...})`, `hub.ready()`. The full message list is in `app/public/connector.js`.
- `?watch=1` on the hub (tests, screenshots) adds `watch=1` to every framed page; the terminal then never sizes a
  console or types. Never shoot the hub with live plug-ins without it.

The full field list is in the header of `server.py`. Off-screen shot of a tab: `py -3 tests/plugin_shot.py -Plugins plugins -Id <id> -Out x.png`.
