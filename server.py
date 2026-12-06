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


CODEX = os.path.expanduser("~/.codex/sessions")


def _tail(f, n=600000):
    with open(f, "rb") as fh:
        fh.seek(0, 2); size = fh.tell(); fh.seek(max(0, size - n)); raw = fh.read().decode("utf-8", "ignore").splitlines()
    return raw[1:] if size > n else raw


def _clean(t):
    return re.sub(r"\*\*|`|^#+ |\n\s*[-*] ", lambda m: " " if m.group(0).startswith("\n") else "", t.strip(), flags=re.M)


def _kind(tool, f):
    """'live' for a session a person drives (terminal, desktop app), 'run' for a one-off headless run."""
    try:
        with open(f, "rb") as fh: head = fh.read(20000).decode("utf-8", "ignore")
    except Exception: return "run"
    if tool == "claude" and ('"entrypoint":"cli"' in head or '"entrypoint":"claude-desktop"' in head): return "live"
    if tool == "codex" and '"originator":"codex_exec"' not in head: return "live"
    # a headless run started from this page is a session you're having, not a background run
    m = re.search(r'"cwd":"([^"]+)"', head); t = os.path.getctime(f)
    return "page" if m and any(c == m.group(1) and -2 < t - s0 < 30 for c, s0 in _page_starts()) else "run"


def _page_starts():
    try: return [tuple(x) for x in json.load(open(os.path.join(HOME, "codex-page.json")))]
    except Exception: return []


def claude_events(f):
    ev, cwd = [], ""
    for line in _tail(f):
        try: d = json.loads(line)
        except Exception: continue
        cwd = d.get("cwd") or cwd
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
            if x.get("type") == "text" and x.get("text", "").strip(): ev.append({"at": at, "k": "say", "t": _clean(x["text"])[:2000]})
            elif x.get("type") == "tool_use": ev.append({"at": at, "k": "do", "t": _label(x.get("name", "tool"), x.get("input"))})
            elif x.get("type") == "thinking" and (not ev or ev[-1]["k"] != "think"): ev.append({"at": at, "k": "think", "t": "thinking"})
    return ev, cwd


def codex_events(f):
    ev, cwd = [], ""
    for line in _tail(f):
        try: d = json.loads(line)
        except Exception: continue
        p, at = d.get("payload") or {}, _local(d.get("timestamp") or "")
        if d.get("type") in ("session_meta", "turn_context"): cwd = p.get("cwd") or cwd; continue
        if d.get("type") == "event_msg" and p.get("type") == "task_complete":
            err = (p.get("error") or {}).get("message")
            if err: ev.append({"at": at, "k": "err", "t": "failed: " + err[:300]})
            ev.append({"at": at, "k": "done", "t": "finished"}); continue
        if d.get("type") != "response_item": continue
        pt = p.get("type")
        if pt == "message" and p.get("role") in ("user", "assistant"):
            txt = " ".join(x.get("text", "") for x in p.get("content") or [] if isinstance(x, dict)).strip()
            if not txt or txt.startswith("<"): continue
            ev.append({"at": at, "k": "you" if p["role"] == "user" else "say", "t": _clean(txt)[:2000 if p["role"] == "assistant" else 600]})
        elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
            arg = p.get("arguments") or p.get("input") or ""
            try: arg = json.loads(arg).get("cmd") or json.loads(arg).get("command") or arg
            except Exception: pass
            if isinstance(arg, list): arg = " ".join(map(str, arg))
            ev.append({"at": at, "k": "do", "t": (p.get("name") or "shell") + ": " + str(arg).strip().splitlines()[0][:120] if str(arg).strip() else (p.get("name") or "tool")})
        elif pt == "reasoning" and (not ev or ev[-1]["k"] != "think"): ev.append({"at": at, "k": "think", "t": "thinking"})
    return ev, cwd


def _session_files(hours=24):
    out, cut = [], time.time() - hours * 3600
    if os.path.isdir(PROJECTS):
        for x in os.listdir(PROJECTS):
            d = os.path.join(PROJECTS, x)
            if not os.path.isdir(d) or "scratchpad" in x: continue
            for f in os.listdir(d):
                p = os.path.join(d, f)
                if f.endswith(".jsonl") and os.path.getmtime(p) > cut: out.append(("claude", p))
    if os.path.isdir(CODEX):
        for root, _, fs in os.walk(CODEX):
            for f in fs:
                p = os.path.join(root, f)
                if f.endswith(".jsonl") and os.path.getmtime(p) > cut: out.append(("codex", p))
    return out


def sessions():
    """Every Claude Code and Codex session on this machine active in the last day, newest first."""
    rows = []
    for tool, f in _session_files():
        ev, cwd = (claude_events if tool == "claude" else codex_events)(f)
        if not ev: continue
        mt = os.path.getmtime(f); you = [e["t"] for e in ev if e["k"] == "you"]
        name = os.path.basename(cwd.rstrip("/")) if cwd else "?"
        if "/.cerver/work" in cwd: name = "cerver run"
        rows.append({"id": tool + ":" + os.path.basename(f)[:-6], "tool": tool, "kind": _kind(tool, f), "project": name, "title": (you[-1] if you else ev[-1]["t"])[:90],
                     "busy": time.time() - mt < 20 and ev[-1]["k"] != "done", "idle_s": int(time.time() - mt), "mt": mt, "cwd": cwd})
    rows.sort(key=lambda r: -r["mt"])
    return {"sessions": rows[:40]}


def agent_send(tool, text, sid=None, cwd=None):
    """Start a Claude Code or Codex turn without a terminal: a new session in `cwd`, or the next turn of session `sid`.
    Runs the binary directly (not a shell function), so Codex uses your own login, not the Cerver route."""
    import shutil, subprocess
    name = "Claude" if tool == "claude" else "Codex"
    exe = shutil.which(tool) or {"codex": "/opt/homebrew/bin/codex", "claude": os.path.expanduser("~/.local/bin/claude")}[tool]
    uuid = None
    if sid:
        f = next((p for t, p in _session_files(24 * 30) if t + ":" + os.path.basename(p)[:-6] == sid and t == tool), None)
        if not f: return {"error": "no such %s session" % name}
        uuid = os.path.basename(f)[:-6][-36:]
        _, cwd = (claude_events if tool == "claude" else codex_events)(f)
    if tool == "codex":
        args = [exe, "exec", "--skip-git-repo-check", "-c", "model_provider=openai"] + (["resume", uuid] if uuid else []) + [text]
    else:
        args = [exe, "-p"] + (["--resume", uuid] if uuid else []) + [text]
    cwd = os.path.expanduser(cwd or "~")
    if not os.path.isdir(cwd): return {"error": "no such folder: " + cwd}
    t0 = time.time()
    st = (_page_starts() + [(cwd, t0)])[-200:]
    try: json.dump(st, open(os.path.join(HOME, "codex-page.json"), "w"))
    except Exception: pass
    log = open(os.path.join(HOME, tool + "-last.log"), "w+")
    pr = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    for _ in range(12):  # a start-up failure (bad config, no login) shows within a few seconds
        time.sleep(0.25)
        if pr.poll() is not None: break
    if pr.poll() not in (None, 0):
        log.seek(0); out = log.read(); tail = [l for l in out.splitlines() if l.strip()][-3:]
        if "already has an active writer" in out:
            return {"error": "this Codex session is still open in a terminal window. Type there, or close that window and send again."}
        return {"error": name + " stopped: " + " · ".join(tail)[:400]}
    return {"ok": True, "cwd": cwd, "started": t0}


def session(sid):
    for tool, f in _session_files(24 * 7):
        if tool + ":" + os.path.basename(f)[:-6] == sid:
            ev, cwd = (claude_events if tool == "claude" else codex_events)(f); mt = os.path.getmtime(f)
            return {"tool": tool, "cwd": cwd, "busy": time.time() - mt < 20 and bool(ev) and ev[-1]["k"] != "done", "idle_s": int(time.time() - mt), "events": ev[-60:]}
    return None


def activity(project=None):
    """What Claude Code is doing, read from the newest session log (of one project folder, if given)."""
    if not os.path.isdir(PROJECTS): return {"events": [], "busy": False}
    if project and not re.fullmatch(r"[\w.-]+", project): return {"events": [], "busy": False}
    dirs = [x for x in os.listdir(PROJECTS) if not project or x == project]
    files = [os.path.join(d, f) for d in (os.path.join(PROJECTS, x) for x in dirs) if os.path.isdir(d)
             for f in os.listdir(d) if f.endswith(".jsonl")]
    if not files: return {"events": [], "busy": False}
    f = max(files, key=os.path.getmtime); mt = os.path.getmtime(f)
    ev, _ = claude_events(f)
    return {"busy": time.time() - mt < 20, "idle_s": int(time.time() - mt), "events": ev[-14:]}


# ---- Connect with Cerver (OAuth 2.1 + PKCE, the same sign-in ChatGPT and claude.ai use) ----
GATEWAY = os.environ.get("CERVER_GATEWAY", "https://gateway.cerver.ai")
CERVER_FILE = os.path.join(HOME, "cerver-connection")  # no extension: never served as a page file
_PENDING = {}  # state -> (verifier, redirect_uri, time)


def _cerver_load():
    try: return json.load(open(CERVER_FILE))
    except Exception: return {}


def _cerver_save(d):
    fd = os.open(CERVER_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(d, f)


def _http(method, path, body=None, token=None, form=False):
    import urllib.request, urllib.error, urllib.parse
    data = None; h = {"Accept": "application/json", "User-Agent": "main-thing"}
    if body is not None:
        if form: data = urllib.parse.urlencode(body).encode(); h["Content-Type"] = "application/x-www-form-urlencoded"
        else: data = json.dumps(body).encode(); h["Content-Type"] = "application/json"
    if token: h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(GATEWAY + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r: return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read() or b"{}")
        except Exception: return e.code, {}


def cerver_connect_url(port):
    import base64, hashlib, secrets, urllib.parse
    redirect = "http://127.0.0.1:%d/cerver/callback" % port
    c = _cerver_load()
    if c.get("client_id") and c.get("redirect_uri") == redirect: cid = c["client_id"]
    else:
        st, r = _http("POST", "/oauth/register", {"client_name": "Main Thing", "redirect_uris": [redirect]})
        if st >= 300 or not r.get("client_id"): raise RuntimeError(r.get("error_description") or r.get("error") or "register failed (%d)" % st)
        cid = r["client_id"]; c.update(client_id=cid, redirect_uri=redirect); _cerver_save(c)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    _PENDING[state] = (verifier, redirect, time.time())
    q = {"client_id": cid, "redirect_uri": redirect, "response_type": "code", "code_challenge": challenge,
         "code_challenge_method": "S256", "state": state, "resource": GATEWAY + "/mcp"}
    return GATEWAY + "/oauth/authorize?" + urllib.parse.urlencode(q)


def cerver_callback(qs):
    state = (qs.get("state") or [""])[0]
    p = _PENDING.pop(state, None)
    if not p or time.time() - p[2] > 900: return "That sign-in link expired. Press Connect with Cerver again."
    if qs.get("error"): return "Not connected: " + (qs.get("error_description") or qs["error"])[0]
    c = _cerver_load()
    st, r = _http("POST", "/oauth/token", {"grant_type": "authorization_code", "code": (qs.get("code") or [""])[0],
                  "code_verifier": p[0], "client_id": c.get("client_id", ""), "redirect_uri": p[1]}, form=True)
    if st >= 300 or not r.get("access_token"): return "Not connected: " + str(r.get("error_description") or r.get("error") or st)
    c.update(token=r["access_token"], refresh=r.get("refresh_token"), at=time.time()); _cerver_save(c)
    return None


def cerver_status():
    c = _cerver_load(); tok = c.get("token")
    if not tok: return {"connected": False}
    st, me = _http("GET", "/v2/auth/whoami", token=tok)
    if st == 401 and c.get("refresh"):
        st2, r = _http("POST", "/oauth/token", {"grant_type": "refresh_token", "refresh_token": c["refresh"], "client_id": c.get("client_id", "")}, form=True)
        if st2 < 300 and r.get("access_token"): c["token"] = tok = r["access_token"]; _cerver_save(c); st, me = _http("GET", "/v2/auth/whoami", token=tok)
    if st == 401: return {"connected": False, "removed": True}
    if st >= 300: return {"connected": True, "error": me.get("error") or "Cerver answered %d" % st}
    _, pool = _http("GET", "/v2/pool", token=tok)
    comps = pool.get("computers") or pool.get("computes") or pool.get("machines") or []
    return {"connected": True, "account": me.get("email") or me.get("name") or me.get("account_id"),
            "computers": [{"id": x.get("compute_id") or x.get("id"), "name": x.get("name") or x.get("label"),
                           "state": x.get("state") or ("free" if x.get("online") else "offline"), "mine": bool(x.get("mine"))} for x in comps][:30]}


TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json", ".css": "text/css", ".js": "application/javascript",
         ".svg": "image/svg+xml", ".png": "image/png"}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(s, *a): pass

    def _send(s, code, body, ct):
        s.send_response(code); s.send_header("Content-Type", ct); s.send_header("Cache-Control", "no-store"); s.end_headers(); s.wfile.write(body)

    def _json(s, code, obj): s._send(code, json.dumps(obj).encode(), "application/json")

    def do_POST(s):
        if s.path == "/cerver/disconnect":
            port = s.server.server_address[1]
            if (s.headers.get("Origin") or "") not in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port): return s._json(403, {"error": "not allowed"})
            c = _cerver_load(); [c.pop(k, None) for k in ("token", "refresh", "at")]; _cerver_save(c)
            return s._json(200, {"ok": True})
        if s.path in ("/codex", "/agent"):
            # only this page may start Codex: other sites in the browser can't (Origin check + JSON-only, which forces a preflight we never answer)
            origin = s.headers.get("Origin") or ""
            port = s.server.server_address[1]
            if origin not in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port) or (s.headers.get("Content-Type") or "").split(";")[0] != "application/json":
                return s._json(403, {"error": "not allowed from this origin"})
            n = int(s.headers.get("Content-Length") or 0)
            try: b = json.loads(s.rfile.read(min(n, 200000)) or b"{}")
            except Exception: return s._json(400, {"error": "bad json"})
            text = str(b.get("text") or "").strip()
            if not text: return s._json(400, {"error": "empty message"})
            sid = b.get("sid")
            tool = b.get("tool") or ("codex" if s.path == "/codex" else "")
            if tool not in ("claude", "codex"): return s._json(400, {"error": "tool must be claude or codex"})
            if sid and not re.fullmatch(tool + r":[\w.-]+", str(sid)): return s._json(400, {"error": "bad session id"})
            r = agent_send(tool, text, sid, b.get("cwd"))
            return s._json(400 if "error" in r else 200, r)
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
        if p == "/cerver/connect":
            try: u = cerver_connect_url(s.server.server_address[1])
            except Exception as e: return s._send(502, ("Couldn't reach Cerver: %s" % e).encode(), "text/plain; charset=utf-8")
            s.send_response(302); s.send_header("Location", u); s.end_headers(); return
        if p == "/cerver/callback":
            import urllib.parse
            err = cerver_callback(urllib.parse.parse_qs(s.path.partition("?")[2]))
            s.send_response(302); s.send_header("Location", "/?cerver=" + ("ok" if not err else urllib.parse.quote(err[:200]))); s.end_headers(); return
        if p == "/cerver/status":
            try: return s._json(200, cerver_status())
            except Exception as e: return s._json(200, {"connected": bool(_cerver_load().get("token")), "error": str(e)[:200]})
        if p == "/sessions":
            try: return s._json(200, sessions())
            except Exception as e: return s._json(500, {"error": str(e)})
        if p == "/session":
            import urllib.parse
            sid = urllib.parse.parse_qs(s.path.partition("?")[2]).get("id", [""])[0]
            r = session(sid) if re.fullmatch(r"(claude|codex):[\w.-]+", sid) else None
            return s._json(200, r) if r else s._json(404, {"error": "no such session"})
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
