# Main Thing

A local page for directing Claude Code and Codex. It keeps you on the one thing that matters.

Website: [mainthing.autobirds.com](https://mainthing.autobirds.com)

Claude puts its reply and its questions on the page. You pick, rate 1–5, rule out, add notes or drop images, then press Send. Your answer lands straight in the Claude session that is watching.

![Main Thing](docs/screenshot.png)

- **Your main thing, pinned at the top.** Each thread has its own.
- **Not the main thing:** a list in the sidebar you can reorder, fold and remove from. Promote an item with ↑ main, or start it with ▶ do.
- **Threads:** one per Claude session, so several sessions can share the page without mixing their answers.
- **Questions as option cards**, with labelled fields or a picture. Open any picture big.
- **What Claude is doing, live**, read from Claude Code's own session log on your machine.
- **Keep sending while Claude works.** Answers are saved in your browser until they are sent.
- **Sessions:** your Claude Code and Codex sessions in one list. Start or continue either from the page.
- **How to Work:** run many agents on one job and watch it live.
  - **Team** (the grid): a manager splits the job into parts (columns), several agents do each part (rows), each on its own computer, a combine takes the right things from every answer for that part (so it covers what any one agent missed), a merge puts the parts into one change, and a test runs the project's checks on the merge.
  - **Tournament:** every agent answers the same question; a judge keeps the better of two until one wins.
  - **Funnel, Map, Critic loop, Angles:** sketch many and build the best two; one agent per item; write, attack and fix; a circle of agents each looking a different way.
  - Each agent can get its own copy of a project folder to read and edit; your real files are not touched. Runs on this computer, on your own Claude and Codex logins, up to 16 agents.
- **Your phone (with Cerver):** pair it once with a 6-digit code and open the page over Cerver net.

Python 3 standard library only, no install. Works on its own computer with no account. [Cerver](https://cerver.ai) is optional: connect it to see your other computers and to open the page from your phone.

## What leaves your computer

- The page and all its data (`~/.mainthing`: replies, your answers, uploads, runs) stay on your computer.
- **Cerver, only if you connect it:** signing in (OAuth), and reading your list of computers. The sign-in token is stored in `~/.mainthing/cerver-connection` (readable only by you). No messages, files or answers are sent to Cerver.
- **Claude and Codex:** the agents you start send their prompts to Anthropic or OpenAI, under your own login, as they always do.
- The page listens on `127.0.0.1`, plus your Cerver net address when it is up. A device on Cerver net gets in only after pairing with a code shown on your computer.

## Use

```bash
ln -s "$PWD/mainthing" ~/.local/bin/mainthing
mainthing                  # start the server and open http://127.0.0.1:7878/
mainthing reply r.json     # Claude writes its next reply and questions
mainthing watch [thread]   # stream answers as they arrive (Claude runs this in a Monitor)
mainthing last 3           # the last answers
mainthing test             # smoke test (needs Playwright: npm i playwright, or set PLAYWRIGHT_PATH)
mainthing stop
```

Data lives in `~/.mainthing`. Set the port with `MAINTHING_PORT` (default 7878). `MAINTHING_NO_NET=1` keeps the page off Cerver net.

## Reply format

```json
{"thread": "main",
 "you": "the user's request, short",
 "reply": "<b>html</b>",
 "main": {"t": "the one main thing", "next": "next step", "why": "why"},
 "threads": {"main": {"t": "Thread label", "later": [{"t": "parked item", "why": "…"}]}},
 "needs_chat": "what needs a yes typed in the terminal",
 "questions": [{"id": "q1", "t": "Title", "why": "context", "multi": 1, "main": 0,
   "o": [{"label": "A", "desc": "…", "rec": true, "fields": [["Pain", "…"], ["Price", "…"]], "pic": "<optional html>"}]}]}
```

Every message the page sends starts with `Thread: <label> (<id>)`, so each Claude session answers only its own.

## License

MIT
