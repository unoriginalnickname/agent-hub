# Hub

The server for running several Claude Code agents side by side (Python, standard library). It starts the agents,
tracks how much usage each account has left, and serves the web page where you watch their terminals and follow the
cards they work on. The page itself is a separate project,
[agent-control-panel](https://github.com/unoriginalnickname/agent-control-panel) (React, TypeScript), pulled in here as
the `app/` submodule.

This is a snapshot of a personal tool I run daily on Windows, not a product. It expects my own folder layout
(`F:/development/...`) and helper tools that are not in this repository. To try the page without any of that, clone
agent-control-panel and run its demo. `accounts.json` holds invented accounts.

Licence: [MIT](LICENSE); `claude-plugins/obsidian-notes` is by Mark Rogers, under its own MIT licence.

## What it does

- **Accounts.** Shows the usage left on each account, picks one for every new agent, and holds a start when none has
  room.
- **Agents.** Starts agents in terminal tabs and draws them as a tree, so an agent started by another sits under it.
- **Hand-offs.** An agent near its context limit starts its own successor, which takes the same place in the tree.
- **Board.** Frames a [Backlog.md](https://github.com/MrLesk/Backlog.md) board, with card and spend numbers beside it.
- **Plug-ins.** Any local web page can get its own tab from one JSON file.

## Running it

```
py -3 server.py
```

This serves the hub on http://127.0.0.1:8765 and opens it (`-NoOpen` serves only, `-Port <n>` picks another port).

The page lives in the `app/` submodule, so run `cd app; npm install` once in a new checkout. Its public demo is the
same code with a mock API; the hub builds it without the demo layer (`npm run build:live`).

## Tests

```
py -3 tests/run.py                  # everything
py -3 tests/run.py server launch    # only these
```

The run builds the page first when `app/dist` is missing or older than its sources, exits non-zero on any failure, and
writes its log to `cache/tests.log`.

## Starting an agent from an agent

```
py -3 start.py [-Folder ..] [-Profile ..] [-Model ..] [-Effort ..] [-Account ..] [-Card n] [-Message ..]
```

Run from inside an agent terminal tab, the new agent appears under its starter in the agent list. Profiles are in
`profiles.json`: the default, `worker`, uses Sonnet at medium effort, and `-Profile deep` uses Opus at high effort.
Without `-Account` the hub picks one. `-Relay` hands the current agent's place to a successor.

## Plug-ins

A tool that has its own local page gets a hub tab from one file, `plugins/<id>.json`. No hub code changes and no
restart: the hub re-reads the folder every few seconds.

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

- `name`, `page` and `start` are required. `page` and `alive` must be on 127.0.0.1 or localhost.
- `state`: a JSON file the tool writes itself. Its fields fill the `{field}` placeholders in `page` and `alive`.
- `alive` (defaults to `page`): the tool counts as running when this answers 200. `alive_match` is checked against the
  JSON answer.
- A tool that is not running shows "not running" and its `start` command. The hub never starts it.
- `place: "agents"` makes the tool the Agents tab's workspace instead of giving it its own tab.
- `uses` / `gives`: what the hub sends the page (`accounts`, `theme`, `shown`) and what the page may ask of the hub
  (`sheet`, `tab`, `needs`, `open`). The page loads `<hub origin>/connector.js`; the message list is in
  `app/public/connector.js`.

The full field list is in the header of `server.py`.
