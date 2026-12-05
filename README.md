# Main Thing

A local page for steering Claude Code. It keeps you on the one thing that matters.

Claude puts its reply and its questions on the page. You pick, rate 1–5, rule out, add notes or drop images, then press Send. Your answer lands straight in the Claude session that is watching.

![Main Thing](docs/screenshot.png)

- **Your main thing, pinned at the top.** Each thread has its own.
- **Not the main thing:** a list in the sidebar you can reorder, fold and remove from. Promote an item with ↑ main, or start it with ▶ do.
- **Threads:** one per Claude session, so several sessions can share the page without mixing their answers.
- **Questions as option cards**, with labelled fields or a picture. Open any picture big.
- **What Claude is doing, live**, read from Claude Code's own session log on your machine.
- **Keep sending while Claude works.** Answers are saved in your browser until they are sent.

Everything runs on `127.0.0.1`. Nothing leaves your computer. Python 3 standard library only, no install.

## Use

```bash
ln -s "$PWD/steer" ~/.local/bin/steer
steer                  # start the server and open http://127.0.0.1:7878/
steer reply r.json     # Claude writes its next reply and questions
steer watch [thread]   # stream answers as they arrive (Claude runs this in a Monitor)
steer last 3           # the last answers
steer test             # smoke test (needs Playwright: npm i playwright, or set PLAYWRIGHT_PATH)
steer stop
```

Data lives in `~/.steer`. Set the port with `STEER_PORT` (default 7878).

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
