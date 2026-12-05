#!/usr/bin/env python3
"""Steer server: serves the page, takes answers (POST /inbox), shows what Claude Code is doing (GET /activity).

Local only (127.0.0.1). Standard library only.
Data lives in ~/.steer (or $STEER_HOME): claude-out.json (Claude's reply + questions), inbox.jsonl (your answers).
"""
import http.server, json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser(os.environ.get("STEER_HOME", "~/.steer"))
PORT = int(os.environ.get("STEER_PORT", "7878"))
INBOX = os.path.join(HOME, "inbox.jsonl")
OUT = os.path.join(HOME, "claude-out.json")
UPLOADS = os.path.join(HOME, "uploads")
IMG_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp", "image/heic": ".heic"}
PROJECTS = os.path.expanduser("~/.claude/projects")
os.makedirs(HOME, exist_ok=True)


def _label(name, i):
    if not isinstance(i, dict): return name
    for k in ("description", "query", "pattern", "url", "skill", "intent"):
        if i.get(k): return f"{name}: {str(i[k])[:120]}"
    for k in ("file_path", "path", "notebook_path"):
        if i.get(k): return f"{name}: {os.path.basename(str(i[k]))}"
    if i.get("prompt"): return f"{name}: {str(i['prompt'])[:80]}"
    if i.get("command"):  # never show the command itself (it can hold secrets): only the programs it runs
        progs = []
        for seg in re.split(r"&&|\|\||;|\|", str(i["command"]).split("\n")[0]):
            w = [x for x in seg.strip().split() if "=" not in x and not x.startswith("-")]
            if not w or w[0] in ("cd", "echo", "sleep", "export"): continue
            prog = os.path.basename(w[0])
            sub = w[1] if len(w) > 1 and re.fullmatch(r"[a-z][a-z-]{1,15}", w[1]) and prog in ("git", "npm", "npx", "gh", "wrangler", "node", "steer") else ""
            if re.fullmatch(r"[\w.+-]{1,24}", prog): progs.append((prog + " " + sub).strip())
        progs = list(dict.fromkeys(progs))[:3]
        return "Running " + (", ".join(progs) if progs else "a command")
    return name


def _local(ts):
    try:
        t = time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
        import calendar
        return time.strftime("%H:%M:%S", time.localtime(calendar.timegm(t)))
    except Exception:
        return ""


def activity(project=None):
    """What Claude Code is doing, read from the newest session log (of one project folder, if given)."""
    if not os.path.isdir(PROJECTS): return {"events": [], "busy": False}
    dirs = [x for x in os.listdir(PROJECTS) if not project or x == project]
    if project and not re.fullmatch(r"[\w.-]+", project): return {"events": [], "busy": False}
    files = [os.path.join(d, f) for d in (os.path.join(PROJECTS, x) for x in dirs) if os.path.isdir(d)
             for f in os.listdir(d) if f.endswith(".jsonl")]
    if not files: return {"events": [], "busy": False}
    f = max(files, key=os.path.getmtime); mt = os.path.getmtime(f)
    with open(f, "rb") as fh:
        fh.seek(0, 2); fh.seek(max(0, fh.tell() - 600000)); raw = fh.read().decode("utf-8", "ignore").splitlines()[1:]
    ev = []
    for line in raw:
        try: d = json.loads(line)
        except Exception: continue
        t, m = d.get("type"), d.get("message") or {}
        if t not in ("user", "assistant") or d.get("isSidechain"): continue
        at, c = _local(d.get("timestamp") or ""), m.get("content")
        if t == "user":
            txt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in (c or []) if isinstance(x, dict) and x.get("type") == "text")
            txt = txt.strip()
            if txt and not txt.startswith("<") and "SYSTEM NOTIFICATION" not in txt and not d.get("isMeta"):
                ev.append({"at": at, "k": "you", "t": txt[:300]})
            continue
        for x in c if isinstance(c, list) else []:
            if x.get("type") == "text" and x.get("text", "").strip(): ev.append({"at": at, "k": "say", "t": x["text"].strip()[:400]})
            elif x.get("type") == "tool_use": ev.append({"at": at, "k": "do", "t": _label(x.get("name", "tool"), x.get("input"))})
            elif x.get("type") == "thinking" and (not ev or ev[-1]["k"] != "think"): ev.append({"at": at, "k": "think", "t": "thinking"})
    return {"busy": time.time() - mt < 20, "idle_s": int(time.time() - mt), "events": ev[-14:]}


TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json", ".css": "text/css", ".js": "application/javascript",
         ".svg": "image/svg+xml", ".png": "image/png"}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(s, *a): pass

    def _send(s, code, body, ct):
        s.send_response(code); s.send_header("Content-Type", ct); s.send_header("Cache-Control", "no-store"); s.end_headers(); s.wfile.write(body)

    def _json(s, code, obj): s._send(code, json.dumps(obj).encode(), "application/json")

    def do_POST(s):
        if s.path == "/upload":  # an image dropped or pasted on the page; Claude opens it from the saved path
            ct = (s.headers.get("Content-Type") or "").split(";")[0].strip()
            n = int(s.headers.get("Content-Length") or 0)
            if ct not in IMG_EXT: return s._json(400, {"error": "images only"})
            if not 0 < n <= 15 * 1024 * 1024: return s._json(400, {"error": "image too big (15 MB max)"})
            import urllib.parse
            base = re.sub(r"[^\w.-]+", "-", os.path.splitext(urllib.parse.unquote(s.headers.get("X-Filename") or "image"))[0])[:40].strip("-") or "image"
            os.makedirs(UPLOADS, exist_ok=True)
            path = os.path.join(UPLOADS, time.strftime("%Y%m%d-%H%M%S-") + base + IMG_EXT[ct])
            with open(path, "wb") as f: f.write(s.rfile.read(n))
            return s._json(200, {"path": path})
        if s.path != "/inbox": return s.send_error(404)
        n = int(s.headers.get("Content-Length") or 0)
        try: d = json.loads(s.rfile.read(n) or b"{}")
        except Exception: return s._json(400, {"error": "bad json"})
        text = (d.get("text") or "").strip()
        if not text: return s._json(400, {"error": "empty"})
        rec = {"at": time.strftime("%H:%M:%S"), "page": d.get("page", "steer"), "text": text[:20000]}
        with open(INBOX, "a") as f: f.write(json.dumps(rec) + "\n")
        return s._json(200, {"ok": True})

    def do_GET(s):
        p = s.path.split("?")[0]
        if p in ("/", "/steer", "/questions.html", "/steer.html"):
            return s._send(200, open(os.path.join(HERE, "steer.html"), "rb").read(), TYPES[".html"])
        if p == "/claude-out.json":
            try: return s._send(200, open(OUT, "rb").read(), TYPES[".json"])
            except FileNotFoundError: return s._json(200, {"v": 0, "reply": "", "questions": []})
        if p == "/activity":
            import urllib.parse
            q = urllib.parse.parse_qs(s.path.partition("?")[2]).get("project", [None])[0]
            try: return s._json(200, activity(q))
            except Exception as e: return s._json(500, {"error": str(e)})
        if p == "/health": return s._json(200, {"ok": True, "home": HOME, "page": os.path.getmtime(os.path.join(HERE, "steer.html"))})
        f = os.path.realpath(os.path.join(HOME, p.lstrip("/")))  # extra files Claude drops next to the reply (images)
        if f.startswith(os.path.realpath(HOME) + os.sep) and os.path.isfile(f) and os.path.splitext(f)[1] in TYPES and not f.endswith(".jsonl"):
            return s._send(200, open(f, "rb").read(), TYPES[os.path.splitext(f)[1]])
        s.send_error(404)


if __name__ == "__main__":
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(f"steer on http://127.0.0.1:{PORT}  (data: {HOME})", flush=True)
    srv.serve_forever()
