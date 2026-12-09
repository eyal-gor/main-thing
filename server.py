#!/usr/bin/env python3
"""Main Thing server: serves the page, takes answers (POST /inbox), shows what Claude Code is doing (GET /activity).

Local only (127.0.0.1). Standard library only.
Data lives in ~/.mainthing (or $MAINTHING_HOME): claude-out.json (Claude's reply + questions), inbox.jsonl (your answers).
"""
import http.server, json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser(os.environ.get("MAINTHING_HOME", "~/.mainthing"))
PORT = int(os.environ.get("MAINTHING_PORT", "7878"))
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
            sub = w[1] if len(w) > 1 and re.fullmatch(r"[a-z][a-z-]{1,15}", w[1]) and prog in ("git", "npm", "npx", "gh", "wrangler", "node", "mainthing") else ""
            if re.fullmatch(r"[\w.+-]{1,24}", prog): progs.append((prog + " " + sub).strip())
        progs = list(dict.fromkeys(progs))[:3]
        return "Running " + (", ".join(progs) if progs else "a command")
    return name


class _At(str):
    """A clock time for display that also remembers its moment (epoch seconds), so the page can order events against threads."""
    ts = 0


def _local(ts):
    try:
        t = time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
        import calendar
        e = calendar.timegm(t); a = _At(time.strftime("%H:%M:%S", time.localtime(e))); a.ts = e
        return a
    except Exception:
        return ""


CODEX = os.path.expanduser("~/.codex/sessions")


def _tail(f, n=4000000):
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
            if x.get("type") == "text" and x.get("text", "").strip(): ev.append({"at": at, "k": "say", "t": x["text"].strip()[:60000]})  # raw: the page draws markdown and ```html blocks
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
            ev.append({"at": at, "k": "you" if p["role"] == "user" else "say", "t": txt.strip()[:60000] if p["role"] == "assistant" else _clean(txt)[:600]})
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


_CODE = os.path.realpath(os.path.expanduser("~/Code"))
_FOLD = {}
def _folders(tool, f, cwd):
    """The project folders a session has worked in: where it started, then the ones its tools touched most (from tool inputs only)."""
    mt = os.path.getmtime(f)
    if _FOLD.get(f, (0,))[0] == mt: return _FOLD[f][1]
    pat = re.compile(r"(?:%s|~/Code)/([A-Za-z0-9][\w.-]*)" % re.escape(_CODE))
    n = {}
    for line in _tail(f):
        if not any(k in line for k in ('"tool_use"', '"function_call"', '"custom_tool_call"', '"local_shell_call"')): continue
        for m in pat.findall(line):
            m = m.rstrip(".")
            if os.path.isdir(os.path.join(_CODE, m)): n[m] = n.get(m, 0) + 1
    home = os.path.relpath(os.path.realpath(cwd), _CODE).split(os.sep)[0] if cwd and os.path.realpath(cwd).startswith(_CODE + os.sep) else None
    out = ([home] if home else []) + [k for k, c in sorted(n.items(), key=lambda x: -x[1]) if k != home and c >= 2][:5]
    _FOLD[f] = (mt, out)
    return out


# A session is named by what it works on, not by the folder it started in. A small model names it from the
# person's last few messages; names are kept in topics.json and redone after a few new messages.
_TOPICS = {"d": None, "q": [], "busy": set()}
def _topics():
    if _TOPICS["d"] is None:
        try: _TOPICS["d"] = json.load(open(os.path.join(HOME, "topics.json")))
        except Exception: _TOPICS["d"] = {}
    return _TOPICS["d"]


def _topic_job(sid, asks, folders, n):
    import subprocess, tournament
    prompt = ("Name what this coding session is working on, in 2 to 4 plain words, like \"Main Thing routing\", \"Noknok sign-up\" or \"100 Baggers screener\". "
              "Prefer the product or project name the person uses over folder names. Weigh the latest messages most.\n\nFolders it worked in: %s\n\nThe person's messages, oldest first:\n%s\n\nReply with the name only."
              % (", ".join(folders) or "?", "\n".join("- " + a for a in asks)))
    try:
        p = subprocess.run([tournament._exe("claude"), "-p", "--no-session-persistence", "--model", "haiku", "--tools", "", "--", prompt],
                           cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        name = (p.stdout or "").strip().splitlines()[-1].strip(" .\"'*`") if (p.stdout or "").strip() else ""
    except Exception: name = ""
    if name and len(name) <= 40:
        d = _topics(); d[sid] = {"n": n, "topic": name}
        try:
            tmp = os.path.join(HOME, "topics.json.tmp"); json.dump(d, open(tmp, "w")); os.replace(tmp, os.path.join(HOME, "topics.json"))
        except Exception: pass
    _TOPICS["busy"].discard(sid)


def _topic(sid, ev, folders):
    """This session's topic name if known; asks for a new one in the background when it has none or 3+ new messages came in."""
    asks = [e["t"].replace("\n", " ")[:160] for e in ev if e["k"] == "you" and not e["t"].startswith(("This session is being continued", "Caveat:", "[Request interrupted"))]
    asks = asks or ["(Claude said) " + e["t"].replace("\n", " ")[:160] for e in ev if e["k"] == "say"][-3:]  # no messages from you in the recent log: name it from its own replies
    c = _topics().get(sid)
    if asks and (not c or len(asks) - c.get("n", 0) >= 3 or len(asks) < c.get("n", 0)) and sid not in _TOPICS["busy"] and len(_TOPICS["busy"]) < 2:
        import threading
        _TOPICS["busy"].add(sid)
        threading.Thread(target=_topic_job, args=(sid, asks[-8:], folders, len(asks)), daemon=True).start()
    return (c or {}).get("topic")


def sessions():
    """Every Claude Code and Codex session on this machine active in the last day, newest first."""
    rows = []
    for tool, f in _session_files():
        ev, cwd = (claude_events if tool == "claude" else codex_events)(f)
        if not ev: continue
        mt = os.path.getmtime(f); you = [e["t"] for e in ev if e["k"] == "you"]
        name = os.path.basename(cwd.rstrip("/")) if cwd else "?"
        if "/.cerver/work" in cwd: name = "cerver run"
        sid, kind = tool + ":" + os.path.basename(f)[:-6], _kind(tool, f)
        folders = _folders(tool, f, cwd)
        rows.append({"id": sid, "tool": tool, "kind": kind, "project": name, "title": (you[-1] if you else ev[-1]["t"])[:90],
                     "topic": _topic(sid, ev, folders) if kind != "run" and "/.cerver/" not in cwd else None, "folders": folders,
                     "busy": time.time() - mt < 20 and ev[-1]["k"] != "done", "idle_s": int(time.time() - mt), "mt": mt, "cwd": cwd})
    rows.sort(key=lambda r: -r["mt"])
    return {"sessions": rows[:40]}


ROUTE = """Route a message to the coding session it belongs to. Look only; change nothing.

Message: {q}

Open sessions on this computer. Each: n · tool · topic · folders it works in · idle time, then the last things the person asked it:
{rows}

Rules:
- Pick the session whose project the message is about: it names the project or product, or describes work that session has been doing.
- {cur}
- If the message is plainly about a project or product that no session above works on, answer NEW.
- SURE is high when the message names that project/product or clearly continues that work; low when it's a guess.
- HIDE: sessions idle over 3 hours that look finished, never the picked one. Empty if none.

Reply with exactly four lines:
SESSION: <n, or NEW>
SURE: <high or low>
WHY: <one short sentence>
HIDE: <comma-separated n, or empty>"""


def _asks(sid, n=3):
    """The last few real things the person typed in a session (skipping resumes and system notes)."""
    d = session(sid) or {}
    you = [e["t"] for e in d.get("events", []) if e["k"] == "you" and not e["t"].startswith(("This session is being continued", "Caveat:", "[Request interrupted"))]
    return [y.replace("\n", " ")[:140] for y in you[-n:]]


def route(text, current=None):
    """Pick the open session a message belongs to (or say a new one is needed), plus idle sessions worth hiding.
    With `current` (the session the message was typed in), short follow-ups stay there."""
    import subprocess, tournament
    allr = [r for r in sessions()["sessions"] if r["kind"] != "run" and "/.cerver/" not in (r["cwd"] or "")]
    live = allr[:12] + [r for r in allr[12:] if r["id"] == current]
    if not live: return {"pick": None, "why": "no open sessions", "hide": []}
    rows = "\n".join("%d · %s · %s · %s · idle %s%s\n    asked: %s" % (i + 1, r["tool"], r.get("topic") or "?", ", ".join(r.get("folders") or []) or r["cwd"] or r["project"], ago(r["idle_s"]), "  (the message was typed here)" if r["id"] == current else "",
                       " | ".join(_asks(r["id"])) or r["title"]) for i, r in enumerate(live))
    cn = next((i + 1 for i, r in enumerate(live) if r["id"] == current), None)
    cur = ("It was typed in session %d. A short reply or follow-up with no project of its own (yes, push it, show more, why?) stays in %d." % (cn, cn)) if cn else "Nothing else."
    try:
        p = subprocess.run([tournament._exe("claude"), "-p", "--no-session-persistence", "--model", "haiku", "--tools", "", "--", ROUTE.format(q=text[:3000], rows=rows, cur=cur)],
                           cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        out = p.stdout or ""
    except subprocess.TimeoutExpired:
        return {"error": "choosing a session took over a minute"}
    m = re.search(r"SESSION:\s*\**\s*(\d+|NEW)", out, re.I)
    if not m: return {"error": "couldn't choose a session (%s)" % ((out or p.stderr or "no answer").strip()[-160:])}
    why = re.search(r"WHY:\s*(.+)", out); why = (why.group(1).strip() if why else "")[:200]
    pick = live[int(m.group(1)) - 1] if m.group(1).isdigit() and 0 < int(m.group(1)) <= len(live) else None
    hm = re.search(r"HIDE:\s*([\d,\s]*)", out); nums = [int(x) for x in re.findall(r"\d+", hm.group(1))] if hm else []
    hide = [live[n - 1] for n in nums if 0 < n <= len(live) and live[n - 1] is not pick and live[n - 1]["idle_s"] > 3 * 3600 and not live[n - 1]["busy"] and live[n - 1]["id"] != current]
    sm = lambda r: {"id": r["id"], "tool": r["tool"], "project": r["project"], "topic": r.get("topic"), "title": r["title"], "mt": r["mt"]}
    sure = bool(re.search(r"SURE:\s*\**\s*high", out, re.I))
    return {"pick": sm(pick) if pick else None, "sure": sure, "why": why, "hide": [sm(r) for r in hide], "others": [sm(r) for r in live[:6] if r is not pick]}


def ago(s): return "now" if s < 60 else "%d min" % (s // 60) if s < 3600 else "%d h" % (s // 3600)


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
            return {"tool": tool, "cwd": cwd, "busy": time.time() - mt < 20 and bool(ev) and ev[-1]["k"] != "done", "idle_s": int(time.time() - mt), "events": [dict(e, ts=getattr(e.get("at"), "ts", 0)) for e in ev[-60:]]}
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
    _STATUS["v"] = None
    return None


_STATUS = {"t": 0, "v": None}


def cerver_status(fresh=False):
    """Cached for 10 minutes: every call to Cerver keeps its database awake (and billed)."""
    if not fresh and _STATUS["v"] is not None and time.time() - _STATUS["t"] < 600 and _cerver_load().get("token"):
        return _STATUS["v"]
    v = _cerver_status()
    _STATUS.update(t=time.time(), v=v)
    return v


def _cerver_status():
    c = _cerver_load(); tok = c.get("token")
    if not tok: return {"connected": False}
    st, me = _http("GET", "/v2/auth/whoami", token=tok)
    if st == 401 and c.get("refresh"):
        st2, r = _http("POST", "/oauth/token", {"grant_type": "refresh_token", "refresh_token": c["refresh"], "client_id": c.get("client_id", "")}, form=True)
        if st2 < 300 and r.get("access_token"): c["token"] = tok = r["access_token"]; _cerver_save(c); st, me = _http("GET", "/v2/auth/whoami", token=tok)
    if st == 401:  # the connection was removed on cerver.ai
        [c.pop(k, None) for k in ("token", "refresh", "at")]; _cerver_save(c)
        return {"connected": False, "removed": True}
    if st >= 300: return {"connected": True, "error": me.get("error") or "Cerver answered %d" % st}
    _, pool = _http("GET", "/v2/pool", token=tok)
    comps = pool.get("computers") or pool.get("computes") or pool.get("machines") or []
    return {"connected": True, "account": me.get("email") or me.get("name") or me.get("account_id"),
            "computers": [{"id": x.get("compute_id") or x.get("id"), "name": x.get("name") or x.get("label"),
                           "state": x.get("state") or ("free" if x.get("online") else "offline"), "mine": bool(x.get("mine")),
                           "here": _is_here(x)} for x in comps][:30]}


def _is_here(x):
    """True for the Cerver computer that is this Mac (its relay registers under the hostname)."""
    import socket
    h = socket.gethostname().split(".")[0].lower()
    return h in {str(x.get("relay_name") or "").lower(), str(x.get("name") or "").lower()}


PHONES = os.path.join(HOME, "phones")  # paired devices (no extension: never served)
_PAIR = {"code": None, "exp": 0, "tries": 0}


def _phone_tokens():
    try: return json.load(open(PHONES))
    except Exception: return {}


def net_address():
    """This Mac's Cerver net address (100.96.x.x), if Cerver net is up."""
    import subprocess
    try: out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
    except Exception: return None
    m = re.search(r"inet (100\.96\.\d+\.\d+)", out)
    return m.group(1) if m else None


PAIR_PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Main Thing</title>
<style>body{font:16px -apple-system,system-ui,sans-serif;margin:0;min-height:100vh;display:grid;place-items:center;background:#fff;color:#111;padding:16px;box-sizing:border-box}
@media(prefers-color-scheme:dark){body{background:#151515;color:#eee}input{background:#222;color:#eee}}
.c{max-width:340px;text-align:center}.l{width:44px;height:44px;border-radius:50%;background:currentColor;margin:0 auto 18px;display:grid;place-items:center}.l b{color:#fff;mix-blend-mode:difference;font-size:20px}
h1{font-size:22px;margin:0 0 8px}p{opacity:.65;line-height:1.5;margin:0 0 20px}
input{font-size:28px;letter-spacing:.3em;text-align:center;width:200px;padding:10px;border:1px solid #8886;border-radius:12px}
button{display:block;margin:16px auto 0;font-size:16px;padding:11px 24px;border-radius:999px;border:0;background:#111;color:#fff}
@media(prefers-color-scheme:dark){button{background:#eee;color:#111}}#e{color:#d33;margin-top:12px;min-height:1em}</style>
<div class=c><div class=l><b>1</b></div><h1>Pair this phone</h1><p>On your Mac, open Main Thing, press ⚙, then <b>Pair a phone</b>. Type the 6-digit code here.</p>
<input id=c inputmode=numeric maxlength=6 autocomplete=one-time-code autofocus><button id=b>Pair</button><div id=e></div></div>
<script>document.getElementById('b').onclick=function(){fetch('/pair',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:document.getElementById('c').value})}).then(function(r){return r.json()}).then(function(d){if(d.ok)location.reload();else document.getElementById('e').textContent=d.error})};
document.getElementById('c').onkeydown=function(e){if(e.key==='Enter')document.getElementById('b').click()};</script>"""


def clean_msg(t):
    """The words you typed: without the page's 'Thread:' / 'Answers:' / 'Note:' wrapping."""
    t = re.sub(r"^Thread: [^\n]*\n", "", t)
    t = re.sub(r"^Answers:\s*\n?", "", t)
    t = re.sub(r"^Note: ", "", t, flags=re.M)
    return t.strip()


def inbox_tail():
    """The newest inbox records, each with its number n and thread. The server numbers every message as it
    arrives (n), so every device sees the same order. Older records without n are numbered by their time in ms,
    which keeps them below every numbered one written after them."""
    try:
        with open(INBOX, "rb") as f:
            f.seek(0, 2); n = f.tell(); f.seek(max(0, n - 400000)); lines = f.read().decode("utf-8", "ignore").splitlines()[(1 if n > 400000 else 0):]
    except Exception: return []
    out = []
    for l in lines:
        try: r = json.loads(l)
        except Exception: continue
        if not isinstance(r, dict) or not r.get("ts"): continue
        if not isinstance(r.get("n"), int): r["n"] = int(r["ts"] * 1000)
        if not r.get("thread"):
            m = re.match(r"Thread: .*\((\w[\w-]*)\)", r.get("text", ""))
            r["thread"] = m.group(1) if m else "main"
        out.append(r)
    return out


def add_msg(text, thread, cid, page):
    """Append one message with the next number. The same cid twice (a retry whose first try did arrive) is stored once."""
    import fcntl
    with open(INBOX + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two devices sending at once still get distinct, ordered numbers
        recs = inbox_tail()
        if cid:
            for r in recs:
                if r.get("cid") == cid: return r["n"]
        n = max([r["n"] for r in recs] or [0]) + 1
        rec = {"n": n, "cid": cid or None, "thread": thread, "at": time.strftime("%H:%M:%S"), "ts": time.time(), "page": page, "text": text}
        with open(INBOX, "a") as f: f.write(json.dumps(rec) + "\n")
        return n


def thread_msgs(recs):
    """Your messages from every device: one list per thread in server order (newest 40), threads with no reply yet included."""
    out = {}
    for r in sorted(recs, key=lambda r: r["n"]):
        out.setdefault(r["thread"], []).append({"n": r["n"], "cid": r.get("cid"), "at": r.get("at", "")[:5], "text": clean_msg(r.get("text", ""))[:3000]})
    return {k: v[-40:] for k, v in out.items()}


def mark_read(d, recs):
    """Replies written before replies recorded `read` get one from time: the newest message of their thread that arrived
    before the reply was saved. Replies with `read` are placed by what Claude actually read."""
    def fill(x, t):
        if isinstance(x, dict) and x.get("v") and not isinstance(x.get("read"), int):
            x["read"] = max([r["n"] for r in recs if r["thread"] == t and r["ts"] * 1e9 <= x["v"]] or [0])
    fill(d, d.get("thread") or "main")  # files from before threads: the top-level reply is the current one
    for t, th in (d.get("threads") or {}).items():
        if isinstance(th, dict): fill(th.get("cur"), t)
    for h in d.get("history") or []:
        if isinstance(h, dict): fill(h, h.get("thread") or "main")


LOCAL_TEAM = 4  # Think without Cerver: a Team of up to 4 agents on this computer
# Cerver is optional: everything works on this computer alone. Connecting adds your other computers and the phone over Cerver net.


TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json", ".css": "text/css", ".js": "application/javascript",
         ".svg": "image/svg+xml", ".png": "image/png"}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(s, *a): pass

    def _send(s, code, body, ct):
        s.send_response(code); s.send_header("Content-Type", ct); s.send_header("Cache-Control", "no-store"); s.end_headers(); s.wfile.write(body)

    def _json(s, code, obj): s._send(code, json.dumps(obj).encode(), "application/json")

    def _own_origin(s):
        port = s.server.server_address[1]; host = s.server.server_address[0]
        ok = {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port, "http://%s:%d" % (host, port)}
        # on Cerver net the phone may use the computer's name (my-computer:7878): the page's own address
        hh = s.headers.get("Host") or ""
        if host != "127.0.0.1" and re.fullmatch(r"[a-z0-9-]+(\.cerver)?:%d" % port, hh): ok.add("http://" + hh)
        return (s.headers.get("Origin") or "") in ok

    # ---- the phone: the page also listens on this Mac's Cerver net address, and a device there
    # must pair once with a 6-digit code shown on the Mac (Settings). Nothing else on the network gets in.
    def _phone_ok(s):
        ip = s.client_address[0]
        if ip in ("127.0.0.1", "::1"): return True
        p = s.path.split("?")[0]
        if p == "/ping": s._json(200, {"mainthing": True}); return False  # lets the Cerver phone app find this page
        if p == "/pair" and s.command == "POST": s._pair(); return False
        tok = _phone_tokens()
        ck = dict(x.strip().split("=", 1) for x in (s.headers.get("Cookie") or "").split(";") if "=" in x)
        if ck.get("mt") and ck["mt"] in tok: return True
        if s.command == "GET" and p in ("/", "/mainthing"): s._send(200, PAIR_PAGE.encode(), "text/html; charset=utf-8")
        else: s._json(401, {"error": "pair this device first"})
        return False

    def _pair(s):
        n = int(s.headers.get("Content-Length") or 0)
        try: code = str(json.loads(s.rfile.read(min(n, 1000)) or b"{}").get("code", "")).strip()
        except Exception: code = ""
        P = _PAIR
        if P["tries"] >= 5 or not P["code"] or time.time() > P["exp"]:
            return s._json(400, {"error": "No code waiting. On your Mac open Main Thing → ⚙ → Pair a phone."})
        if code != P["code"]:
            P["tries"] += 1; return s._json(400, {"error": "Wrong code."})
        import secrets
        t = secrets.token_urlsafe(32); P.update(code=None)
        toks = _phone_tokens(); toks[t] = {"at": time.time(), "ua": (s.headers.get("User-Agent") or "")[:120]}
        fd = os.open(PHONES, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f: json.dump(toks, f)
        s.send_response(200); s.send_header("Content-Type", "application/json")
        s.send_header("Set-Cookie", "mt=%s; Max-Age=31536000; Path=/; HttpOnly; SameSite=Strict" % t); s.end_headers()
        s.wfile.write(b'{"ok": true}')

    def do_POST(s):
        if not s._phone_ok(): return
        return s._post()

    def _post(s):
        if s.path == "/pair/new":
            if s.client_address[0] not in ("127.0.0.1", "::1") or not s._own_origin(): return s._json(403, {"error": "only on this Mac"})
            import secrets
            _PAIR.update(code="%06d" % secrets.randbelow(10**6), exp=time.time() + 600, tries=0)
            na = net_address()
            return s._json(200, {"code": _PAIR["code"], "url": ("http://%s:%d/" % (na, PORT)) if na else None,
                                 "phones": len(_phone_tokens())})
        if s.path == "/pair/forget":
            if s.client_address[0] not in ("127.0.0.1", "::1") or not s._own_origin(): return s._json(403, {"error": "only on this Mac"})
            fd = os.open(PHONES, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f: json.dump({}, f)
            return s._json(200, {"ok": True})
        if s.path == "/cerver/disconnect":
            if not s._own_origin(): return s._json(403, {"error": "not allowed"})
            c = _cerver_load(); [c.pop(k, None) for k in ("token", "refresh", "at")]; _cerver_save(c)
            _STATUS["v"] = None
            return s._json(200, {"ok": True})
        if s.path == "/route":  # pick the session a typed message belongs to, or say a new one is needed
            if not s._own_origin() or (s.headers.get("Content-Type") or "").split(";")[0] != "application/json":
                return s._json(403, {"error": "not allowed from this origin"})
            n = int(s.headers.get("Content-Length") or 0)
            try: b = json.loads(s.rfile.read(min(n, 200000)) or b"{}")
            except Exception: return s._json(400, {"error": "bad json"})
            cur = b.get("current")
            r = route(str(b.get("text") or "").strip() or "?", cur if isinstance(cur, str) and re.fullmatch(r"(claude|codex):[\w.-]+", cur) else None)
            return s._json(400 if "error" in r else 200, r)
        if s.path in ("/codex", "/agent"):
            # only this page may start Codex: other sites in the browser can't (Origin check + JSON-only, which forces a preflight we never answer)
            if not s._own_origin() or (s.headers.get("Content-Type") or "").split(";")[0] != "application/json":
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
            cw, why = b.get("cwd"), None
            if not sid:   # a new session: find its project in the Code folder, or make a new p_NN_name one
                import tournament
                cw = tournament.resolve_folder(cw)
                if not cw or cw == "auto":
                    path, why, new = tournament.find_folder(text, allow_new=True)
                    if new: cw = tournament.new_project(new); why = "new project: " + (why or new)
                    elif path: cw = path
                    else: return s._json(400, {"error": "couldn't pick a folder (%s). Type one in the Folder box." % (why or "no answer")})
            r = agent_send(tool, text, sid, cw)
            if why and "ok" in r: r["folder_why"] = why
            return s._json(400 if "error" in r else 200, r)
        if s.path == "/tournament/apply":  # write a finished run's combined changes into the real project
            if not s._own_origin() or (s.headers.get("Content-Type") or "").split(";")[0] != "application/json":
                return s._json(403, {"error": "not allowed from this origin"})
            try: b = json.loads(s.rfile.read(min(int(s.headers.get("Content-Length") or 0), 2000)) or b"{}")
            except Exception: return s._json(400, {"error": "bad json"})
            rid = str(b.get("id") or "")
            if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}", rid): return s._json(400, {"error": "bad id"})
            import tournament
            try: return s._json(200, {"ok": True, "applied": tournament.apply(HOME, rid)})
            except (ValueError, FileNotFoundError) as e: return s._json(400, {"error": str(e)})
        if s.path == "/tournament":  # Think as a tournament: N agents answer, judges pick until one is left
            if not s._own_origin() or (s.headers.get("Content-Type") or "").split(";")[0] != "application/json":
                return s._json(403, {"error": "not allowed from this origin"})
            n = int(s.headers.get("Content-Length") or 0)
            try: b = json.loads(s.rfile.read(min(n, 200000)) or b"{}")
            except Exception: return s._json(400, {"error": "bad json"})
            q = str(b.get("q") or "").strip()
            if not q: return s._json(400, {"error": "empty question"})
            import tournament
            # Think without Cerver: Team with up to 4 agents, on this computer. Everything else needs Connect with Cerver.
            local_ok = b.get("kind") == "team" and int(b.get("parts") or 2) * int(b.get("tries") or 1) <= LOCAL_TEAM
            if not local_ok and not _cerver_load().get("token"):
                return s._json(402, {"error": "This needs Cerver. Without it, How to Work runs Team with up to %d agents." % LOCAL_TEAM, "need": "cerver"})
            th = str(b.get("thread") or "main")[:100]
            cx = str(b.get("ctx") or "")[:6000]
            cw = b.get("cwd") or None  # the project the agents copy: set by whoever starts the run (the page passes the thread's folder)
            mx = b.get("mix") if b.get("mix") in ("claude", "codex", "freehand") else None   # which tools the agents use; none = mix both
            au = b.get("auto") is not False   # find the right folder first, unless the person typed one
            try: tid = (tournament.start_team(HOME, q[:20000], int(b.get("parts") or 2), int(b.get("tries") or 1), th, cx, cw, mx, au) if b.get("kind") == "team"
                        else tournament.start_flow(HOME, b["kind"], q[:20000], int(b.get("n") or 4), th, cx, cw, mx, au) if b.get("kind") in tournament.FLOWS
                        else tournament.start(HOME, q[:20000], int(b.get("n") or 8), th, cx, cw, mx, au))
            except ValueError as e: return s._json(400, {"error": str(e)})
            return s._json(200, {"ok": True, "id": tid})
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
        th = str(d.get("thread") or "")
        if not re.fullmatch(r"\w[\w-]*", th):
            m = re.match(r"Thread: .*\((\w[\w-]*)\)", text); th = m.group(1) if m else "main"
        cid = str(d.get("cid") or "")[:64]
        return s._json(200, {"ok": True, "n": add_msg(text[:20000], th, cid, d.get("page", "mainthing"))})

    def do_GET(s):
        if not s._phone_ok(): return
        return s._get()

    def _get(s):
        p = s.path.split("?")[0]
        if p in ("/", "/mainthing", "/questions.html", "/mainthing.html"):
            return s._send(200, open(os.path.join(HERE, "mainthing.html"), "rb").read(), TYPES[".html"])
        if p == "/claude-out.json":
            try:
                d = json.load(open(OUT))
            except FileNotFoundError: d = {"v": 0, "reply": "", "questions": []}
            recs = inbox_tail(); mark_read(d, recs); d["msgs"] = thread_msgs(recs)
            return s._send(200, json.dumps(d).encode(), TYPES[".json"])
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
        if p == "/folders":  # the project folders a new session can start in (newest first), for the page's search box
            import tournament
            out = []
            for rt in tournament.allowed_roots():
                for d in os.listdir(rt):
                    fp = os.path.join(rt, d)
                    if d.startswith(".") or not os.path.isdir(fp): continue
                    try: out.append({"name": d, "path": fp, "mt": os.path.getmtime(fp)})
                    except OSError: pass
            out.sort(key=lambda x: -x["mt"])
            return s._json(200, {"folders": out[:500]})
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
        if p == "/tournaments":
            import tournament, urllib.parse
            th = urllib.parse.parse_qs(s.path.partition("?")[2]).get("thread", [None])[0]
            return s._json(200, {"tournaments": tournament.listing(HOME, th)})
        if p == "/health": return s._json(200, {"ok": True, "home": HOME, "page": os.path.getmtime(os.path.join(HERE, "mainthing.html"))})
        f = os.path.realpath(os.path.join(HOME, p.lstrip("/")))  # extra files Claude drops next to the reply (images)
        if f.startswith(os.path.realpath(HOME) + os.sep) and os.path.isfile(f) and os.path.splitext(f)[1] in TYPES and not f.endswith(".jsonl"):
            return s._send(200, open(f, "rb").read(), TYPES[os.path.splitext(f)[1]])
        s.send_error(404)


if __name__ == "__main__":
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(f"mainthing on http://127.0.0.1:{PORT}  (data: {HOME})", flush=True)
    na = os.environ.get("MAINTHING_NO_NET") is None and net_address()
    if na:  # also on Cerver net, for your phone (paired devices only)
        import threading
        try:
            net = http.server.ThreadingHTTPServer((na, PORT), H)
            threading.Thread(target=net.serve_forever, daemon=True).start()
            print(f"  and on Cerver net: http://{na}:{PORT}  (pair a phone from ⚙ on the Mac)", flush=True)
        except OSError as e: print(f"  Cerver net: {e}", flush=True)
    srv.serve_forever()
