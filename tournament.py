"""How to Work as a tournament: N agents answer the same question, a judge compares two answers at a time,
and the better one goes on until one is left. Runs Claude and Codex on this Mac, on your own logins.

State lives in ~/.mainthing/tournaments/<id>.json so the page can draw the bracket while it fills in."""
import json, os, random, re, shutil, subprocess, threading, time

SIZES = (4, 8, 16)
AT_ONCE = 4            # agents running at the same time (your plan's rate limits)
ANSWER_SECS = 480      # one contestant
JUDGE_SECS = 180       # one comparison

ANSWER = """You are one of {n} contestants answering the same question independently. A judge will compare your answer
with another contestant's and keep the better one, round after round.

Question:
{q}

Give your single best answer. Lead with the answer itself in the first sentence, then the reasons.
Be concrete; take a clear position where the question asks for one. At most 250 words. Plain text, no preamble."""

JUDGE = """Two contestants answered the same question. Pick the better answer: more correct, more useful, more concrete,
better reasoned. Length is not a virtue.

Question:
{q}

=== Answer A ===
{a}

=== Answer B ===
{b}

Reply with exactly two lines:
WINNER: A or B
WHY: one short sentence."""

_LOCK = threading.Lock()


def _exe(tool):
    return shutil.which(tool) or {"codex": "/opt/homebrew/bin/codex", "claude": os.path.expanduser("~/.local/bin/claude"),
                                  "freehand": os.path.expanduser("~/.local/bin/freehand")}[tool]


WORKDIR = """You are working in your own private copy of the project, at {w}. Read any file you need. You may change files
here; nobody else sees this copy, and your changes are kept only if your work is picked.

"""

CTX = """This comes from an ongoing conversation between a person and their Claude session. What was said just before:
{c}

"""


def _run(tool, prompt, cwd, secs, ctx="", work=None):
    """work: the agent's own copy of the project. It runs inside it and may edit files there."""
    if ctx: prompt = CTX.format(c=ctx) + prompt
    if work: prompt = WORKDIR.format(w=work) + prompt
    """One headless turn. Returns (text, error). Nothing is saved as a session, so runs don't fill the sidebar."""
    os.makedirs(cwd, exist_ok=True)
    out = os.path.join(cwd, "out.txt")
    run_in = work or cwd
    if tool == "codex":
        args = [_exe("codex"), "exec", "--skip-git-repo-check", "--ephemeral", "-c", "model_provider=openai", "-o", out] + (["-s", "workspace-write"] if work else []) + [prompt]
    elif tool == "freehand":
        # Microsoft's Freehand (github.com/microsoft/FreeHand): one bash tool, the model decides the rest. Headless: summary on stdout.
        # It has no sandbox and no read-only mode, so it always runs inside the agent's own folder (its copy, or its scratch folder).
        if not os.path.exists(_exe("freehand")):
            text, e2 = _run("claude", prompt, cwd, secs, "", work)
            return (text and "(Freehand isn't installed on this computer; Claude did this one.)\n\n" + text), e2
        args = [_exe("freehand"), "-p", prompt]
    else:
        args = [_exe("claude"), "-p", "--no-session-persistence"] + (["--permission-mode", "acceptEdits"] if work else []) + [prompt]
    try:
        p = subprocess.run(args, cwd=run_in, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=secs)
    except subprocess.TimeoutExpired:
        return None, "took longer than %d min" % (secs // 60)
    text = (open(out).read() if tool == "codex" and os.path.exists(out) else p.stdout or "").strip()
    if p.returncode != 0 or not text:
        tail = [l for l in (p.stderr or p.stdout or "").splitlines() if l.strip()][-2:]
        err = (" · ".join(tail) or "no answer")[:300]
        if tool in ("codex", "freehand") and "usage limit" in err.lower():  # Codex is out for now: Claude takes the turn
            text, e2 = _run("claude", prompt, cwd, secs, "", work)
            return (text and "(%s hit its usage limit; Claude did this one.)\n\n" % tool.title() + text), e2
        return None, err
    return text, None


def clone(src, dst):
    """The agent's own copy of the project folder: an APFS clone, so it takes seconds and shares disk with the original."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst): shutil.rmtree(dst)  # a leftover copy (a re-run): cp would nest the new one inside it
    r = subprocess.run(["cp", "-cR", src, dst], capture_output=True, text=True)
    if r.returncode != 0: raise RuntimeError("couldn't copy %s: %s" % (src, (r.stderr or "")[:200]))
    return dst


SKIP = {".git", "node_modules", ".DS_Store", "__pycache__", ".venv", "venv", "dist", "build", ".next"}


def changes(base, copy, max_bytes=60000):
    """What an agent changed in its copy, compared with the snapshot taken when the run started.
    Returns {"files": [{"path", "kind": added|changed|removed}], "diff": unified diff text (cut at max_bytes)}."""
    import difflib, filecmp
    files = []
    def walk(rel):
        a, b = os.path.join(base, rel), os.path.join(copy, rel)
        na = set(os.listdir(a)) if os.path.isdir(a) else set()
        nb = set(os.listdir(b)) if os.path.isdir(b) else set()
        for n in sorted((na | nb) - SKIP):
            r = os.path.join(rel, n) if rel else n
            pa, pb = os.path.join(base, r), os.path.join(copy, r)
            if os.path.isdir(pa) or os.path.isdir(pb):
                if os.path.islink(pa) or os.path.islink(pb): continue
                walk(r); continue
            if not os.path.exists(pa): files.append({"path": r, "kind": "added"})
            elif not os.path.exists(pb): files.append({"path": r, "kind": "removed"})
            elif not filecmp.cmp(pa, pb, shallow=False): files.append({"path": r, "kind": "changed"})
    walk("")
    out, size = [], 0
    for f in files:
        def lines(p):
            try: return open(p, encoding="utf-8").read().splitlines(keepends=True) if os.path.exists(p) else []
            except Exception: return ["(binary file)\n"]
        d = "".join(difflib.unified_diff(lines(os.path.join(base, f["path"])), lines(os.path.join(copy, f["path"])), "a/" + f["path"], "b/" + f["path"]))
        if size + len(d) > max_bytes: out.append("… (%s and more: diff cut here)\n" % f["path"]); break
        out.append(d); size += len(d)
    return {"files": files, "diff": "".join(out)}


def apply(home, rid):
    """Copy the run's final changes into the real project. A file is only written if the project still has it exactly
    as it was when the run started; anything you changed since is left alone and reported."""
    import filecmp
    s = json.load(open(os.path.join(home, "tournaments", rid + ".json")))
    res, base, proj = s.get("result") or {}, s.get("base"), s.get("project")
    if not (res.get("copy") and base and proj): raise ValueError("this run has no changes to apply")
    if s.get("applied"): raise ValueError("already applied")
    done, skipped = [], []
    for f in res.get("files", []):
        r = f["path"]; src, was, dst = os.path.join(res["copy"], r), os.path.join(base, r), os.path.join(proj, r)
        same = (not os.path.exists(was) and not os.path.exists(dst)) or (os.path.exists(was) and os.path.exists(dst) and filecmp.cmp(was, dst, shallow=False))
        if not same: skipped.append(r); continue
        if f["kind"] == "removed":
            if os.path.exists(dst): os.remove(dst)
        else:
            os.makedirs(os.path.dirname(dst) or proj, exist_ok=True); shutil.copy2(src, dst)
        done.append(r)
    s["applied"] = {"at": time.time(), "files": done, "skipped": skipped}
    with _LOCK:
        tmp = os.path.join(home, "tournaments", rid + ".tmp"); json.dump(s, open(tmp, "w")); os.replace(tmp, os.path.join(home, "tournaments", rid + ".json"))
    return s["applied"]


MERGE_CODE = """

You are also merging CODE. Your own copy of the project is at {w} (a clean copy, as it was when the run started).
Each agent changed its own copy; their changes are below as diffs. Build ONE combined change in your copy:
take the combined result for each part, apply it, resolve conflicts, leave out scratch or helper files the agents made,
then check it works (run the project's tests or a quick check if there is one). In your answer, list the files you
changed and how you checked them.

{diffs}"""


def diffs_text(players, limit=90000):
    out, size = [], 0
    for p in players:
        ch = p.get("changes") or {}
        if not ch.get("files"): continue
        d = "=== %s's changes ===\n%s" % (p.get("name") or p.get("label") or p.get("tool"), ch["diff"])
        if size + len(d) > limit: out.append("(more diffs left out: too long)"); break
        out.append(d); size += len(d)
    return "\n\n".join(out) or "(no agent changed any files)"


class Tournament:
    only = None   # "claude", "codex" or "freehand": every agent in the run uses that one. None mixes Claude and Codex.

    def T(self, tool):
        return self.only or tool

    def use(self, mix):
        """Pick which tools the run uses: mix (default), claude, codex or freehand."""
        self.only = mix if mix in ("claude", "codex", "freehand") else None
        self.s["mix"] = self.only or "mix"
        for p in self.s.get("players", []): p["tool"] = self.T(p["tool"])
        return self

    def __init__(self, home, q, n, thread, ctx="", project=None):
        self.ctx = ctx; self.project = project
        self.dir = os.path.join(home, "tournaments")
        os.makedirs(self.dir, exist_ok=True)
        self.id = time.strftime("%Y%m%d-%H%M%S-") + "%04x" % random.getrandbits(16)
        tools = ["claude", "codex"] * (n // 2)
        self.s = {"id": self.id, "thread": thread, "q": q, "n": n, "status": "running", "created": time.time(),
                  "where": "this Mac", "winner": None, "project": project,
                  "players": [{"i": i, "tool": tools[i], "state": "waiting", "answer": None, "error": None, "secs": None} for i in range(n)],
                  "rounds": []}
        size = n
        while size > 1:   # round r has size/2 matches; match k takes the winners of k*2 and k*2+1 below it
            self.s["rounds"].append([{"state": "waiting", "a": None, "b": None, "winner": None, "why": None} for _ in range(size // 2)])
            size //= 2
        self.sem = threading.Semaphore(AT_ONCE)
        self.save()

    def save(self):
        with _LOCK:
            tmp = os.path.join(self.dir, self.id + ".tmp")
            json.dump(self.s, open(tmp, "w")); os.replace(tmp, os.path.join(self.dir, self.id + ".json"))

    def snapshot(self):
        """A copy of the project as it is when the run starts: what every agent's changes are compared against."""
        if self.project and not self.s.get("base"):
            self.s["base"] = clone(self.project, os.path.join(self.dir, self.id, "base", os.path.basename(self.project.rstrip("/")))); self.save()

    def report(self, p):
        """After an agent finishes: what it changed in its copy."""
        if p.get("copy") and self.s.get("base"):
            try: p["changes"] = changes(self.s["base"], p["copy"])
            except Exception as e: p["changes"] = {"files": [], "diff": "", "error": str(e)[:200]}

    def result(self, copy):
        """The run's final copy: its changes are what Apply writes into the project."""
        if copy and self.s.get("base"):
            ch = changes(self.s["base"], copy); self.s["result"] = {"copy": copy, "files": ch["files"], "diff": ch["diff"]}; self.save()

    def start(self, auto=False):
        """auto: first find the folder the task is about (inside the allowed folders), then copy it."""
        if not auto:
            self.snapshot(); threading.Thread(target=self._main, daemon=True).start(); return self.id
        self.s["picking"] = True; self.save()
        def go():
            try: self.pick_folder()
            except Exception as e: self.s["folder_why"] = "couldn't pick a folder (%s); kept %s" % (str(e)[:100], self.project or "none")
            self.s["picking"] = False; self.s["project"] = self.project; self.save()
            self.snapshot(); self._main()
        threading.Thread(target=go, daemon=True).start()
        return self.id

    def pick_folder(self):
        """One quick read-only agent looks through the allowed folders and names the one this task's code lives in."""
        hint = ("The conversation this came from was in %s, but the task may be about another project." % self.project) if self.project else ""
        path, why, _ = find_folder(self.s["q"], self.ctx, hint)
        if path is False: self.s["folder_why"] = "%s; kept %s" % (why, self.project or "none"); return
        self.project = path; self.s["folder_why"] = why

    def _copy(self, p, d):
        if not self.project: return None
        w = clone(self.project, os.path.join(d, os.path.basename(self.project.rstrip("/"))))
        p["copy"] = w; return w

    def _play(self, i):
        p = self.s["players"][i]
        with self.sem:
            p["state"] = "running"; self.save(); t0 = time.time()
            d = os.path.join(self.dir, self.id, "p%d" % i)
            w = self._copy(p, d)
            text, err = _run(p["tool"], ANSWER.format(n=self.s["n"], q=self.s["q"]), d, ANSWER_SECS, self.ctx, w)
        p.update(state="done" if text else "failed", answer=text, error=err, secs=round(time.time() - t0))
        self.report(p); self.save()

    def _judge(self, r, k, a, b):
        try: self._judge1(r, k, a, b)
        except Exception as e:
            self.s["rounds"][r][k].update(state="done", winner=a, why="judge crashed (%s); the first answer went on" % str(e)[:100]); self.save()

    def _judge1(self, r, k, a, b):
        m = self.s["rounds"][r][k]
        m.update(a=a, b=b)
        A, B = self.s["players"][a], self.s["players"][b]
        swap = random.random() < 0.5  # the judge sees them in random order, so "first" is no advantage
        x, y = (B, A) if swap else (A, B)
        with self.sem:
            m["state"] = "judging"; self.save()
            text, err = _run(self.T("claude"), JUDGE.format(q=self.s["q"], a=x["answer"], b=y["answer"]),
                             os.path.join(self.dir, self.id, "r%dm%d" % (r, k)), JUDGE_SECS, self.ctx)
        pick = re.search(r"WINNER:\s*([AB])", text or "")
        why = re.search(r"WHY:\s*(.+)", text or "")
        if not pick:  # a judge that failed doesn't decide: the faster answer goes on, and we say so
            w, reason = (a if (A["secs"] or 1e9) <= (B["secs"] or 1e9) else b), "judge failed (%s); the faster answer went on" % (err or "no verdict")
        else:
            w = (x if pick.group(1) == "A" else y)["i"]; reason = why.group(1).strip() if why else ""
        m.update(state="done", winner=w, why=reason[:300]); self.save()

    def _main(self):
        try:
            ts = [threading.Thread(target=self._play, args=(i,), daemon=True) for i in range(self.s["n"])]
            [t.start() for t in ts]
            # who stands at each slot of each level: level 0 = the contestants
            def side(r, k):
                if r == 0:
                    p = self.s["players"][k]
                    return ("ready", k) if p["state"] == "done" else ("out", None) if p["state"] == "failed" else ("wait", None)
                m = self.s["rounds"][r - 1][k]
                return ("ready", m["winner"]) if m["state"] == "done" and m["winner"] is not None else ("out", None) if m["state"] == "out" else ("wait", None)
            judges = []
            while True:
                busy = False
                for r, matches in enumerate(self.s["rounds"]):
                    for k, m in enumerate(matches):
                        if m["state"] != "waiting": busy |= m["state"] == "judging"; continue
                        (sa, a), (sb, b) = side(r, 2 * k), side(r, 2 * k + 1)
                        if sa == "wait" or sb == "wait": busy = True; continue
                        if sa == "out" and sb == "out": m.update(state="out", why="neither answered"); self.save(); continue
                        if sa == "out" or sb == "out":  # walkover: the one that answered goes on
                            m.update(state="done", a=a, b=b, winner=a if sa == "ready" else b, why="the other one didn't answer"); self.save(); continue
                        m["state"] = "judging"; self.save()
                        t = threading.Thread(target=self._judge, args=(r, k, a, b), daemon=True); t.start(); judges.append(t); busy = True
                final = self.s["rounds"][-1][0]
                if final["state"] in ("done", "out"):
                    if final.get("winner") is not None: self.result(self.s["players"][final["winner"]].get("copy"))
                    self.s.update(status="done" if final["state"] == "done" else "failed", winner=final.get("winner"), ended=time.time())
                    self.save(); return
                time.sleep(1)
        except Exception as e:
            self.s.update(status="failed", error=str(e)[:300]); self.save()


PICK_SECS = 120
PICK = """Find the project folder this task is about. Look only; change nothing.

Task: {q}

{hint}

Allowed folders (the answer must be a project folder inside one of these):
{roots}

List and search the allowed folders (folder names, README or PLAN files, and grep for words from the task) until you find the project whose code the task is about. If the task needs no code at all, answer none.

Reply with exactly two lines:
FOLDER: <absolute path of the project folder, or none>
WHY: <one short sentence>"""


def find_folder(q, ctx="", hint="", allow_new=False):
    """A read-only agent picks the project folder a task is about, inside the allowed folders.
    Returns (path, why, new_name): path None = no folder needed; path False = couldn't decide.
    With allow_new, a task that fits no project gets new_name (and path None)."""
    roots = allowed_roots()
    if not roots: return False, "no allowed folders", None
    extra = ("\nIf no existing project fits, answer FOLDER: new <short_snake_case_name> (2-3 words) for a new project instead." if allow_new else "")
    prompt = (CTX.format(c=ctx) if ctx else "") + PICK.format(q=q[:4000], roots="\n".join(roots), hint=hint) + extra
    # read-only: it may look in the allowed folders but has no tool that writes or runs anything
    args = [_exe("claude"), "-p", "--no-session-persistence", "--allowedTools", "Read", "Grep", "Glob", "LS",
            "--disallowedTools", "Edit", "Write", "Bash", "NotebookEdit", "WebFetch", "WebSearch"]
    for rt in roots[1:]: args += ["--add-dir", rt]
    try:
        p = subprocess.run(args + ["--", prompt], cwd=roots[0], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=PICK_SECS)
        text, err = (p.stdout or "").strip(), ((p.stderr or "").strip()[-200:] or None)
    except subprocess.TimeoutExpired:
        text, err = None, "took longer than %d s" % PICK_SECS
    m = re.search(r"FOLDER:\s*(new\s+[\w-]+|\S+)", text or "")
    why = re.search(r"WHY:\s*(.+)", text or ""); why = (why.group(1).strip() if why else "")[:200]
    if not m: return False, "couldn't pick a folder (%s)" % (err or "no answer"), None
    f = m.group(1).strip().rstrip(".")
    if allow_new and f.lower().startswith("new "):
        name = re.sub(r"[^a-z0-9_]+", "_", f[4:].lower()).strip("_")[:40] or "project"
        return None, why, name
    if f.lower() == "none": return None, why or "no code folder needed", None
    r = os.path.realpath(os.path.expanduser(f))
    if not os.path.isdir(r) or not any(r != rt and r.startswith(rt + os.sep) for rt in roots):
        return False, "the picked folder %s isn't inside the allowed folders" % f, None
    return r, why, None


def new_project(name):
    """~/Code/p_NN_name, numbered after the highest p_NN there."""
    root = allowed_roots()[0]
    nums = [int(m.group(1)) for d in os.listdir(root) for m in [re.match(r"p_(\d+)_", d)] if m]
    path = os.path.join(root, "p_%d_%s" % ((max(nums) + 1) if nums else 1, name))
    os.makedirs(path)
    return path


def resolve_folder(f):
    """A folder typed on the page: a full path, ~/…, or just a project name like p_75_cerver_ai (looked up in the allowed folders)."""
    f = (f or "").strip()
    if not f or "/" in f or f.startswith("~"): return os.path.expanduser(f) if f else f
    for rt in allowed_roots():
        if os.path.isdir(os.path.join(rt, f)): return os.path.join(rt, f)
    return f


def allowed_roots():
    """Folders Think may pick a project from: MAINTHING_FOLDERS (colon-separated), else ~/Code."""
    raw = os.environ.get("MAINTHING_FOLDERS") or os.path.expanduser("~/Code")
    return [os.path.realpath(os.path.expanduser(x)) for x in raw.split(":") if x.strip() and os.path.isdir(os.path.expanduser(x))]


def _project(cwd):
    if not cwd: return None
    p = os.path.realpath(os.path.expanduser(cwd))
    if not os.path.isdir(p): raise ValueError("no such folder: " + cwd)
    if p in (os.path.realpath(os.path.expanduser("~")), "/"): raise ValueError("pick a project folder, not your whole home folder")
    return p


def start(home, q, n, thread, ctx="", cwd=None, mix=None, auto=False):
    if n not in SIZES: raise ValueError("size must be one of %s" % (SIZES,))
    return Tournament(home, q, n, thread, ctx, _project(cwd)).use(mix).start(auto)


def listing(home, thread=None, limit=6):
    d = os.path.join(home, "tournaments")
    if not os.path.isdir(d): return []
    out = []
    for f in sorted((f for f in os.listdir(d) if f.endswith(".json")), reverse=True):
        try: s = json.load(open(os.path.join(d, f)))
        except Exception: continue
        if thread and s.get("thread") != thread: continue
        if s.get("status") == "running" and time.time() - os.path.getmtime(os.path.join(d, f)) > ANSWER_SECS + 4 * JUDGE_SECS + 120:
            s["status"] = "stopped"  # the page server restarted mid-run
        out.append(s)
        if len(out) >= limit: break
    return out


# ---------- Team: a manager splits the task, each agent works a different part, the manager merges ----------
PLAN = """You are the manager of {p} agents. Split this task into exactly {p} parts that can be worked on independently
and that together cover the whole task. Each part goes to a different agent, who sees the full task and its own part only.

Task:
{q}

Reply with only a JSON array of {p} objects: [{{"title": "2-4 words", "task": "what this agent should do, 1-3 sentences"}}]"""

WORK = """You are one of several agents on a team. The manager gave each agent a different part of the task.

The whole task:
{q}

Your part: {title}
{task}

Do only your part, well. Be concrete, with facts and numbers where they matter. If you're in a copy of the project, make
the change there, don't leave scratch files behind, and end with the files you changed and how you checked them.
At most 300 words. Plain text, no preamble."""

MERGE = """You are the manager. Your agents each worked one part of this task; some parts were done by more than one agent.
Combine their work into one answer to the whole task. Where agents disagree, say which view you take and why.

Task:
{q}

{work}

Write the final answer. Lead with the conclusion. At most 450 words. Plain text."""

SUMMARY = """Several agents did the same part of a task, independently, each on its own computer. Don't pick a winner:
combine them. Go through every answer and take the right things from each, especially what only one agent found and the
others missed, so the result covers more than any single answer. Drop what's wrong (say briefly why).

The whole task:
{q}

This part: {title}
{task}

{work}

Write the combined result for this part only. At most 300 words. Plain text."""

BLIND = """You are the blind-spot checker. A task was split into parts, and each part was answered. Look for what nobody covered:
missing parts, wrong assumptions, risks, contradictions between parts, questions the person will ask next.

Task:
{q}

{work}

List the blind spots, most important first, and fill each one briefly yourself where you can. At most 250 words. Plain text."""

TEST_CODE = """You are the tester. The agents' work was merged into one change in the project copy at {w}.
Test the merged change: run the project's tests, build or type check, whichever it has (look for them; don't invent new
ones), and try the changed behaviour directly where you can. If something fails because of the merge and the fix is small,
fix it in {w} and run the checks again.

Task:
{q}

What the merge says it did:
{merge}

Start your answer with PASS or FAIL, then what you ran and what happened, and any fix you made. At most 200 words. Plain text."""

TEST_TEXT = """You are the tester. Several agents' work on the parts of this task was merged into one answer. Check the merged
answer against the parts: is every correct point from the parts kept, is anything wrong, missing or contradictory?

Task:
{q}

The parts:
{work}

The merged answer:
{merge}

If it holds up, start with PASS and say in one or two lines what you checked. Otherwise start with FIXED, one line on what
was wrong, then a line with only ---, then the corrected full answer (at most 450 words). Plain text."""

MAX_TEAM = 16  # agents at once on this Mac; more needs other computers (not built)


class Team(Tournament):
    def __init__(self, home, q, parts, tries, thread, ctx="", project=None):
        self.ctx = ctx; self.project = project
        self.dir = os.path.join(home, "tournaments")
        os.makedirs(self.dir, exist_ok=True)
        self.id = time.strftime("%Y%m%d-%H%M%S-") + "%04x" % random.getrandbits(16)
        self.s = {"id": self.id, "kind": "team", "thread": thread, "q": q, "n": parts * tries, "parts_n": parts, "tries": tries,
                  "status": "running", "created": time.time(), "where": "this Mac", "project": project,
                  "manager": {"state": "running", "error": None}, "parts": [], "players": [],
                  "merge": {"state": "waiting", "answer": None, "error": None}, "test": {"state": "waiting", "answer": None, "error": None}}
        self.sem = threading.Semaphore(AT_ONCE)
        self.save()

    def _main(self):
        try:
            S = self.s; P = S["parts_n"]
            text, err = _run(self.T("claude"), PLAN.format(p=P, q=S["q"]) + (("\n\nThe project is at %s; look at it before you split." % self.project) if self.project else ""),
                             os.path.join(self.dir, self.id, "plan"), JUDGE_SECS, self.ctx)
            m = re.search(r"\[.*\]", text or "", re.S)
            try: parts = [x for x in json.loads(m.group(0)) if isinstance(x, dict)][:P] if m else []
            except Exception: parts = []
            if not parts:
                S["manager"].update(state="failed", error=err or "the manager didn't return a plan"); S["status"] = "failed"; self.save(); return
            S["manager"]["state"] = "done"
            i = 0
            for k, x in enumerate(parts):
                ws = []
                for j in range(S["tries"]):
                    S["players"].append({"i": i, "tool": self.T(["claude", "codex"][(k + j) % 2]), "part": k, "state": "waiting", "answer": None, "error": None, "secs": None})
                    ws.append(i); i += 1
                S["parts"].append({"title": str(x.get("title", "Part %d" % (k + 1)))[:60], "task": str(x.get("task", ""))[:600], "workers": ws})
            S["n"] = len(S["players"]); self.save()
            ts = {p["i"]: threading.Thread(target=self._work, args=(p,), daemon=True) for p in S["players"]}
            [t.start() for t in ts.values()]
            # a part done by more than one agent is settled by its own summary first; the merge reads one result per part
            cols = [threading.Thread(target=self._column, args=(k, [ts[i] for i in pt["workers"]]), daemon=True) for k, pt in enumerate(S["parts"])]
            [t.start() for t in cols]; [t.join() for t in cols]
            self._merge_all()
        except Exception as e:
            self.s.update(status="failed", error=str(e)[:300]); self.save()

    def _merge_all(self):
            S = self.s
            res = [(k, pt) for k, pt in enumerate(S["parts"]) if pt.get("result")]
            if not res:
                S["merge"].update(state="failed", error="no agent finished"); S["status"] = "failed"; self.save(); return
            work = "\n\n".join("=== Part %d: %s ===\n%s" % (k + 1, pt["title"], pt["result"]) for k, pt in res)
            # no separate blind-spot step: several agents on different computers doing the same part already catch what one misses
            S["merge"]["state"] = "running"; self.save()
            md = os.path.join(self.dir, self.id, "merge"); mw = self._copy(S["merge"], md)
            prompt = MERGE.format(q=S["q"], work=work)
            if mw: prompt += MERGE_CODE.format(w=mw, diffs=diffs_text([p for p in S["players"] if p["state"] == "done"]))
            # with code to merge, Codex merges: its sandbox lets it run the tests; headless Claude can only edit
            mt = self.T("codex" if mw else "claude")
            text, err = _run(mt, prompt, md, ANSWER_SECS + 300, self.ctx, mw)
            S["merge"]["tool"] = mt
            S["merge"].update(state="done" if text else "failed", answer=text, error=err)
            if not text: S.update(status="failed", ended=time.time()); self.save(); return
            self._test(mw, work)
            self.result(mw)
            S.update(status="done", ended=time.time()); self.save()

    def _test(self, mw, work):
        """Test the merge: with code, run the project's own checks on the merged copy (Codex can run commands);
        without code, check the merged answer against the parts and correct it if something was dropped."""
        S = self.s; T = S.setdefault("test", {}); T.update(state="running", answer=None, error=None); self.save()
        td = os.path.join(self.dir, self.id, "test")
        if mw: tt = self.T("codex"); prompt = TEST_CODE.format(w=mw, q=S["q"], merge=S["merge"]["answer"][:6000])
        else: tt = self.T("claude"); prompt = TEST_TEXT.format(q=S["q"], work=work[:60000], merge=S["merge"]["answer"])
        text, err = _run(tt, prompt, td, ANSWER_SECS if mw else JUDGE_SECS, self.ctx, mw)
        T["tool"] = tt
        if not text: T.update(state="failed", error=err); self.save(); return
        head = text.strip().split("\n", 1)[0].upper()
        if not mw and head.startswith("FIXED") and "\n---" in text:
            note, fixed = text.split("\n---", 1)
            S["merge"]["before_test"] = S["merge"]["answer"]; S["merge"]["answer"] = fixed.strip(); text = note.strip()
        T.update(state="done", answer=text, passed=not head.startswith("FAIL")); self.save()

    def _column(self, k, threads):
        [t.join() for t in threads]
        pt = self.s["parts"][k]
        done = [self.s["players"][i] for i in pt["workers"] if self.s["players"][i]["state"] == "done"]
        if not done: pt["sum"] = "failed"; self.save(); return
        if len(pt["workers"]) == 1: pt["result"] = done[0]["answer"]; self.save(); return
        pt["sum"] = "running"; self.save()
        work = "\n\n".join("=== Agent %d (%s) ===\n%s" % (j + 1, p["tool"], p["answer"]) for j, p in enumerate(done))
        with self.sem:
            text, err = _run(self.T("claude"), SUMMARY.format(q=self.s["q"], title=pt["title"], task=pt["task"], work=work),
                             os.path.join(self.dir, self.id, "s%d" % k), JUDGE_SECS, self.ctx)
        pt.update(sum="done" if text else "failed", summary=text, sum_error=err, result=text or done[0]["answer"]); self.save()

    def _work(self, p):
        part = self.s["parts"][p["part"]]
        with self.sem:
            p["state"] = "running"; self.save(); t0 = time.time()
            d = os.path.join(self.dir, self.id, "w%d" % p["i"])
            w = self._copy(p, d)
            text, err = _run(p["tool"], WORK.format(q=self.s["q"], title=part["title"], task=part["task"]), d, ANSWER_SECS, self.ctx, w)
        p.update(state="done" if text else "failed", answer=text, error=err, secs=round(time.time() - t0), name="%s on %s" % (p["tool"].title(), part["title"]))
        self.report(p); self.save()


def start_team(home, q, parts, tries, thread, ctx="", cwd=None, mix=None, auto=False):
    if not (1 <= parts <= 10 and 1 <= tries <= 10) or parts * tries < 2: raise ValueError("pick at least 2 agents")
    if parts * tries > MAX_TEAM: raise ValueError("more than %d agents needs the Mac mini or cloud computers, which isn't built yet" % MAX_TEAM)
    return Team(home, q, parts, tries, thread, ctx, _project(cwd)).use(mix).start(auto)


# ---------- Flows: Funnel, Map, Critic loop. One shape for all three, so the page draws them the same way ----------
# state: stages = [{key, title, nodes: [{label, tool, state, answer, error, secs, copy}]}], final = the answer we hand back

SKETCH = """You are one of {n} agents, each asked to find a DIFFERENT way to do this task. You are approach #{i} of {n}.
Don't build it yet: sketch your approach so a judge can compare it with the others.

Task:
{q}

Give: the approach in one line, how it works (3-6 bullets), why it beats the obvious way, and the main risk.
Take a distinct angle; obvious approaches will be duplicated by others. At most 200 words. Plain text."""

FUNNEL_PICK = """{n} agents each sketched a different approach to this task. Keep the {k} most promising to build for real:
the ones most likely to work and pay off, and different from each other.

Task:
{q}

{work}

Reply with only JSON: {{"keep": [numbers of the kept approaches], "why": "one or two sentences"}}"""

BUILD = """Your approach was picked from several sketches. Now do it for real, in depth.

Task:
{q}

Your approach:
{sketch}

Do the full work: concrete, complete, checked. If you're in a copy of the project, make the changes and say which files
you changed and how you checked them. At most 450 words of write-up. Plain text, no preamble."""

FINAL_PICK = """Two agents each built a different approach to this task in depth. Pick the better result: more correct,
more complete, better checked. Length is not a virtue.

Task:
{q}

=== Result A ===
{a}

=== Result B ===
{b}

Reply with exactly two lines:
WINNER: A or B
WHY: one short sentence."""

LIST = """Turn this task into a list of separate items, one per agent, that can each be done on their own.
Use the items the task names if it names them (files, pages, companies, bugs…); otherwise choose them.
At most {n} items.

Task:
{q}

Reply with only a JSON array: [{{"title": "2-5 words", "task": "what to do for this item, 1-2 sentences"}}]"""

ITEM = """You are one of several agents; each handles one item of a bigger task.

The whole task:
{q}

Your item: {title}
{task}

Do your item only, fully. Be concrete. At most 250 words. Plain text, no preamble."""

GATHER = """Agents each handled one item of this task. Gather their results into one answer: a short summary first, then
the results per item (keep each short), then anything that cuts across items (patterns, conflicts, what to do first).

Task:
{q}

{work}

At most 500 words. Plain text."""

DRAFT = """Do this task. A critic will attack your work afterwards and you will get to fix it, so aim for right, not safe.

Task:
{q}

At most 400 words of write-up (if you're in a copy of the project, make the changes and say what you changed). Plain text."""

CRITIQUE = """You are a hard critic. Find what is wrong or weak in this work: errors, gaps, bad assumptions, unclear parts,
things that won't work. {where}Be specific and rank by importance. Don't rewrite it; say what to fix.

Task:
{q}

=== The work (round {r}) ===
{work}

At most 250 words. If it is genuinely solid, say so and name the one thing still worth improving."""

REVISE = """A critic reviewed your work. Fix every point that is right; push back briefly on any point that is wrong.

Task:
{q}

=== Your work ===
{work}

=== The critique ===
{crit}

Give the improved work in full (if you're in the project copy, make the fixes there and say what changed). At most 450 words."""


def _node(label, tool):
    return {"label": label, "tool": tool, "state": "waiting", "answer": None, "error": None, "secs": None}


class Flow(Tournament):
    kind = None

    def __init__(self, home, q, n, thread, ctx="", project=None):
        self.ctx = ctx; self.project = project
        self.dir = os.path.join(home, "tournaments")
        os.makedirs(self.dir, exist_ok=True)
        self.id = time.strftime("%Y%m%d-%H%M%S-") + "%04x" % random.getrandbits(16)
        self.s = {"id": self.id, "kind": self.kind, "thread": thread, "q": q, "n": n, "status": "running", "created": time.time(),
                  "where": "this Mac", "project": project, "stages": [], "final": None, "why": None}
        self.sem = threading.Semaphore(AT_ONCE)
        self.save()

    def stage(self, key, title, nodes):
        for nd in nodes: nd["tool"] = self.T(nd["tool"])
        st = {"key": key, "title": title, "nodes": nodes}; self.s["stages"].append(st); self.save(); return st

    def step(self, nd, prompt, name, secs=ANSWER_SECS, work=None, copy=False):
        try: return self._step(nd, prompt, name, secs, work, copy)
        except Exception as e:
            nd.update(state="failed", error=str(e)[:200]); self.save()

    def _step(self, nd, prompt, name, secs, work, copy):
        """Run one node. copy=True gives it its own copy of the project; work= reuses an existing copy."""
        with self.sem:
            nd["state"] = "running"; self.save(); t0 = time.time()
            d = os.path.join(self.dir, self.id, name)
            if copy: work = self._copy(nd, d)
            if not work: prompt += "\n\nThere is no project folder: answer in text only, don't create files."
            text, err = _run(nd["tool"], prompt, d, secs, self.ctx, work)
        nd.update(state="done" if text else "failed", answer=text, error=err, secs=round(time.time() - t0))
        self.report(nd); self.save()
        return text

    def many(self, jobs):
        # each job: (node, prompt, name[, secs[, {copy/work}]])
        ts = [threading.Thread(target=self.step, args=j[:4], kwargs=j[4] if len(j) > 4 else {}, daemon=True) for j in jobs]
        [t.start() for t in ts]; [t.join() for t in ts]

    def finish(self, answer, why=None):
        self.s.update(status="done" if answer else "failed", final=answer, why=why, ended=time.time()); self.save()

    def _main(self):
        try: self.run()
        except Exception as e:
            self.s.update(status="failed", error=str(e)[:300]); self.save()


class Funnel(Flow):
    """Try many, then go deep: N quick sketches → keep 2 → those 2 built for real → the better one."""
    kind = "funnel"

    def run(self):
        S = self.s; n = S["n"]; q = S["q"]
        sk = self.stage("sketch", "Sketch", [_node("#%d" % (i + 1), ["claude", "codex"][i % 2]) for i in range(n)])
        self.many([(nd, SKETCH.format(n=n, i=i + 1, q=q), "k%d" % i, JUDGE_SECS) for i, nd in enumerate(sk["nodes"])])
        ok = [i for i, nd in enumerate(sk["nodes"]) if nd["state"] == "done"]
        if not ok: return self.finish(None)
        pk = self.stage("pick", "Keep 2", [_node("pick", "claude")])["nodes"][0]
        if len(ok) <= 2: keep, pk["answer"], pk["state"] = ok, "Only %d sketches came back; both go on." % len(ok), "done"
        else:
            work = "\n\n".join("=== Approach %d ===\n%s" % (i + 1, sk["nodes"][i]["answer"]) for i in ok)
            text = self.step(pk, FUNNEL_PICK.format(n=len(ok), k=2, q=q, work=work), "pick", JUDGE_SECS)
            m = re.search(r"\{.*\}", text or "", re.S); keep = []
            try:
                j = json.loads(m.group(0)); keep = [int(x) - 1 for x in j.get("keep", []) if int(x) - 1 in ok][:2]
                pk["answer"] = "Kept #%s. %s" % (" and #".join(str(k + 1) for k in keep), j.get("why", ""))
            except Exception: pass
            if not keep: keep = ok[:2]; pk["answer"] = (text or "") + "\n(couldn't read the pick; the first two went on)"
        S["keep"] = keep; self.save()
        bd = self.stage("build", "Build", [_node("#%d" % (k + 1), sk["nodes"][k]["tool"]) for k in keep])
        self.many([(nd, BUILD.format(q=q, sketch=sk["nodes"][k]["answer"]), "b%d" % k, ANSWER_SECS, {"copy": True}) for nd, k in zip(bd["nodes"], keep)])
        built = [nd for nd in bd["nodes"] if nd["state"] == "done"]
        if not built: return self.finish(None)
        jd = self.stage("judge", "Judge", [_node("judge", "claude")])["nodes"][0]
        if len(built) == 1:
            jd.update(state="done", answer="Only one build finished; it wins."); built[0]["won"] = True; self.result(built[0].get("copy")); return self.finish(built[0]["answer"], jd["answer"])
        swap = random.random() < 0.5; x, y = (built[1], built[0]) if swap else (built[0], built[1])
        text = self.step(jd, FINAL_PICK.format(q=q, a=x["answer"], b=y["answer"]), "judge", JUDGE_SECS)
        pick = re.search(r"WINNER:\s*([AB])", text or ""); why = re.search(r"WHY:\s*(.+)", text or "")
        w = (x if pick.group(1) == "A" else y) if pick else built[0]
        w["won"] = True; self.result(w.get("copy")); self.finish(w["answer"], (why.group(1).strip() if why else "judge gave no verdict; the first build went on")[:300])


class Map(Flow):
    """One agent per item: a list → one agent each → gathered into one answer."""
    kind = "map"

    def run(self):
        S = self.s; q = S["q"]
        ls = self.stage("list", "List", [_node("items", "claude")])["nodes"][0]
        text = self.step(ls, LIST.format(n=S["n"], q=q) + (("\n\nThe project is at %s; look at it to choose the items." % self.project) if self.project else ""), "list", JUDGE_SECS)
        m = re.search(r"\[.*\]", text or "", re.S)
        try: items = [x for x in json.loads(m.group(0)) if isinstance(x, dict)][:S["n"]] if m else []
        except Exception: items = []
        if not items: ls.update(state="failed", error=ls.get("error") or "no list came back"); return self.finish(None)
        ls["answer"] = "\n".join("%d. %s: %s" % (i + 1, x.get("title", ""), x.get("task", "")) for i, x in enumerate(items)); self.save()
        it = self.stage("items", "One agent each", [dict(_node(str(x.get("title", "item"))[:40], ["claude", "codex"][i % 2]), task=str(x.get("task", ""))[:400]) for i, x in enumerate(items)])
        self.many([(nd, ITEM.format(q=q, title=nd["label"], task=nd["task"]), "i%d" % i, ANSWER_SECS, {"copy": True}) for i, nd in enumerate(it["nodes"])])
        got = [nd for nd in it["nodes"] if nd["state"] == "done"]
        if not got: return self.finish(None)
        g = self.stage("gather", "Gather", [_node("gather", "claude")])["nodes"][0]
        work = "\n\n".join("=== %s ===\n%s" % (nd["label"], nd["answer"]) for nd in got)
        prompt = GATHER.format(q=q, work=work)
        gw = self._copy(g, os.path.join(self.dir, self.id, "gather")) if self.project else None
        if gw: prompt += MERGE_CODE.format(w=gw, diffs=diffs_text(got)); g["tool"] = self.T("codex")
        text = self.step(g, prompt, "gather", ANSWER_SECS + 300, work=gw)
        if text: self.result(gw)
        self.finish(text)


class Critic(Flow):
    """Depth on one answer: Claude writes, Codex attacks, Claude fixes; n rounds."""
    kind = "critic"

    def run(self):
        S = self.s; q = S["q"]; R = S["n"]
        dr = self.stage("draft", "Draft", [_node("draft", "claude")])["nodes"][0]
        work = None
        if self.project:  # one copy for the writer, kept across rounds; the critic reads it
            work = self._copy(dr, os.path.join(self.dir, self.id, "copy"))
        cur = self.step(dr, DRAFT.format(q=q), "draft", work=work)
        if not cur: return self.finish(None)
        for r in range(1, R + 1):
            c = self.stage("c%d" % r, "Critique %d" % r, [_node("critic %d" % r, "codex")])["nodes"][0]
            where = ("The writer's copy of the project is at %s: read the changed files. " % work) if work else ""
            crit = self.step(c, CRITIQUE.format(where=where, q=q, r=r, work=cur), "c%d" % r, JUDGE_SECS + 120)
            if not crit: break
            f = self.stage("f%d" % r, "Fix %d" % r, [_node("fix %d" % r, "claude")])["nodes"][0]
            nxt = self.step(f, REVISE.format(q=q, work=cur, crit=crit), "f%d" % r, work=work)
            if nxt: cur = nxt
        self.result(work); self.finish(cur)


ANGLES = """List {n} genuinely different angles for thinking about this problem: each a different lens, role or way in,
chosen for THIS problem (for example the user, the skeptic, the builder, the money, the long term, the simplest possible,
the radical option, the competitor). No two may overlap.

Problem:
{q}

Reply with only a JSON array: [{{"title": "2-4 words", "lens": "how to look at the problem from here, 1 sentence"}}]"""

ANGLE = """Several agents are each thinking about the same problem from a different angle. Yours:

{title}: {lens}

Problem:
{q}

Think about it only from your angle, fully and concretely: what you see from here that others would miss, and what you
would do. {where}At most 250 words. Plain text, no preamble."""

SYNTH = """Agents each thought about this problem from a different angle. Bring their views together:
1. The answer: what to do, in a few lines, taking the strongest points from every angle.
2. Where the angles agree.
3. Where they pull against each other, and how you'd settle it.
4. What only one angle saw that matters.

Problem:
{q}

{work}

At most 450 words. Plain text."""


class Angles(Flow):
    """A circle of agents: each looks at the problem from a different angle, then one brings the views together."""
    kind = "angles"

    def run(self):
        S = self.s; q = S["q"]
        ls = self.stage("angles", "Pick angles", [_node("angles", "claude")])["nodes"][0]
        text = self.step(ls, ANGLES.format(n=S["n"], q=q), "angles", JUDGE_SECS)
        m = re.search(r"\[.*\]", text or "", re.S)
        try: items = [x for x in json.loads(m.group(0)) if isinstance(x, dict)][:S["n"]] if m else []
        except Exception: items = []
        if not items: ls.update(state="failed", error=ls.get("error") or "no angles came back"); return self.finish(None)
        ls["answer"] = "\n".join("%d. %s: %s" % (i + 1, x.get("title", ""), x.get("lens", "")) for i, x in enumerate(items)); self.save()
        where = ("Your folder is a copy of the project: read it if it helps, but change nothing. " if self.project else "")
        it = self.stage("think", "Each from its angle", [dict(_node(str(x.get("title", "angle"))[:40], ["claude", "codex"][i % 2]), task=str(x.get("lens", ""))[:300]) for i, x in enumerate(items)])
        self.many([(nd, ANGLE.format(q=q, title=nd["label"], lens=nd["task"], where=where), "a%d" % i, ANSWER_SECS, {"copy": bool(self.project)}) for i, nd in enumerate(it["nodes"])])
        got = [nd for nd in it["nodes"] if nd["state"] == "done"]
        if not got: return self.finish(None)
        g = self.stage("synth", "Bring together", [_node("together", "claude")])["nodes"][0]
        work = "\n\n".join("=== %s (%s) ===\n%s" % (nd["label"], nd["task"], nd["answer"]) for nd in got)
        self.finish(self.step(g, SYNTH.format(q=q, work=work), "synth", ANSWER_SECS))


FLOWS = {"funnel": (Funnel, (4, 8)), "map": (Map, (4, 8, 16)), "critic": (Critic, (2, 3, 4)), "angles": (Angles, (4, 6, 8))}


def start_flow(home, kind, q, n, thread, ctx="", cwd=None, mix=None, auto=False):
    cls, sizes = FLOWS[kind]
    if n not in sizes: raise ValueError("size must be one of %s" % (sizes,))
    return cls(home, q, n, thread, ctx, _project(cwd)).use(mix).start(auto)


def remerge(home, rid):
    """Run a Team's merge (and its test) again (after Codex ran out, say), on the work its agents already did."""
    s = json.load(open(os.path.join(home, "tournaments", rid + ".json")))
    if s.get("kind") != "team": raise ValueError("only Team runs")
    t = Team.__new__(Team)
    t.s, t.id, t.dir, t.ctx, t.project = s, rid, os.path.join(home, "tournaments"), "", s.get("project")
    t.sem = threading.Semaphore(AT_ONCE)
    s.update(status="running", merge={"state": "waiting", "answer": None, "error": None}); s.pop("blind", None); s.pop("test", None); s.pop("result", None); t.save()
    def go():
        try: t._merge_all()
        except Exception as e: s.update(status="failed", error=str(e)[:300]); t.save()
    threading.Thread(target=go, daemon=True).start()
    return rid
