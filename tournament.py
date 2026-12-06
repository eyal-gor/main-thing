"""Think as a tournament: N agents answer the same question, a judge compares two answers at a time,
and the better one goes on until one is left. Runs Claude and Codex on this Mac, on your own logins.

State lives in ~/.steer/tournaments/<id>.json so the page can draw the bracket while it fills in."""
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
    return shutil.which(tool) or {"codex": "/opt/homebrew/bin/codex", "claude": os.path.expanduser("~/.local/bin/claude")}[tool]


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
    else:
        args = [_exe("claude"), "-p", "--no-session-persistence"] + (["--permission-mode", "acceptEdits"] if work else []) + [prompt]
    try:
        p = subprocess.run(args, cwd=run_in, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=secs)
    except subprocess.TimeoutExpired:
        return None, "took longer than %d min" % (secs // 60)
    text = (open(out).read() if tool == "codex" and os.path.exists(out) else p.stdout or "").strip()
    if p.returncode != 0 or not text:
        tail = [l for l in (p.stderr or p.stdout or "").splitlines() if l.strip()][-2:]
        return None, (" · ".join(tail) or "no answer")[:300]
    return text, None


def clone(src, dst):
    """The agent's own copy of the project folder: an APFS clone, so it takes seconds and shares disk with the original."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    r = subprocess.run(["cp", "-cR", src, dst], capture_output=True, text=True)
    if r.returncode != 0: raise RuntimeError("couldn't copy %s: %s" % (src, (r.stderr or "")[:200]))
    return dst


class Tournament:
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

    def start(self):
        threading.Thread(target=self._main, daemon=True).start()
        return self.id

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
        self.save()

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
            text, err = _run("claude", JUDGE.format(q=self.s["q"], a=x["answer"], b=y["answer"]),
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
                    self.s.update(status="done" if final["state"] == "done" else "failed", winner=final.get("winner"), ended=time.time())
                    self.save(); return
                time.sleep(1)
        except Exception as e:
            self.s.update(status="failed", error=str(e)[:300]); self.save()


def _project(cwd):
    if not cwd: return None
    p = os.path.realpath(os.path.expanduser(cwd))
    if not os.path.isdir(p): raise ValueError("no such folder: " + cwd)
    if p in (os.path.realpath(os.path.expanduser("~")), "/"): raise ValueError("pick a project folder, not your whole home folder")
    return p


def start(home, q, n, thread, ctx="", cwd=None):
    if n not in SIZES: raise ValueError("size must be one of %s" % (SIZES,))
    return Tournament(home, q, n, thread, ctx, _project(cwd)).start()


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

Do only your part, well. Be concrete, with facts and numbers where they matter. At most 300 words. Plain text, no preamble."""

MERGE = """You are the manager. Your agents each worked one part of this task; some parts were done by more than one agent.
Combine their work into one answer to the whole task. Where agents disagree, say which view you take and why.

Task:
{q}

{work}

Write the final answer. Lead with the conclusion. At most 450 words. Plain text."""

SUMMARY = """Several agents competed on the same part of a task, independently. Pick the right answers: take the strongest
answer as the base, keep any correct point the others found that it missed, and drop what's wrong (say briefly why).

The whole task:
{q}

This part: {title}
{task}

{work}

Write the picked result for this part only. At most 300 words. Plain text."""

BLIND = """You are the blind-spot checker. A task was split into parts, and each part was answered. Look for what nobody covered:
missing parts, wrong assumptions, risks, contradictions between parts, questions the person will ask next.

Task:
{q}

{work}

List the blind spots, most important first, and fill each one briefly yourself where you can. At most 250 words. Plain text."""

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
                  "merge": {"state": "waiting", "answer": None, "error": None}}
        self.sem = threading.Semaphore(AT_ONCE)
        self.save()

    def _main(self):
        try:
            S = self.s; P = S["parts_n"]
            text, err = _run("claude", PLAN.format(p=P, q=S["q"]) + (("\n\nThe project is at %s; look at it before you split." % self.project) if self.project else ""),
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
                    S["players"].append({"i": i, "tool": ["claude", "codex"][(k + j) % 2], "part": k, "state": "waiting", "answer": None, "error": None, "secs": None})
                    ws.append(i); i += 1
                S["parts"].append({"title": str(x.get("title", "Part %d" % (k + 1)))[:60], "task": str(x.get("task", ""))[:600], "workers": ws})
            S["n"] = len(S["players"]); self.save()
            ts = {p["i"]: threading.Thread(target=self._work, args=(p,), daemon=True) for p in S["players"]}
            [t.start() for t in ts.values()]
            # a part done by more than one agent is settled by its own summary first; the merge reads one result per part
            cols = [threading.Thread(target=self._column, args=(k, [ts[i] for i in pt["workers"]]), daemon=True) for k, pt in enumerate(S["parts"])]
            [t.start() for t in cols]; [t.join() for t in cols]
            res = [(k, pt) for k, pt in enumerate(S["parts"]) if pt.get("result")]
            if not res:
                S["merge"].update(state="failed", error="no agent finished"); S["status"] = "failed"; self.save(); return
            work = "\n\n".join("=== Part %d: %s ===\n%s" % (k + 1, pt["title"], pt["result"]) for k, pt in res)
            # blind spots: one agent reads all the picked parts and looks for what nobody covered
            B = S.setdefault("blind", {"state": "running"}); self.save()
            with self.sem:
                text, err = _run("codex", BLIND.format(q=S["q"], work=work), os.path.join(self.dir, self.id, "blind"), ANSWER_SECS, self.ctx)
            B.update(state="done" if text else "failed", answer=text, error=err); self.save()
            if text: work += "\n\n=== Blind spots (what the parts missed) ===\n" + text
            S["merge"]["state"] = "running"; self.save()
            text, err = _run("claude", MERGE.format(q=S["q"], work=work), os.path.join(self.dir, self.id, "merge"), ANSWER_SECS, self.ctx)
            S["merge"].update(state="done" if text else "failed", answer=text, error=err)
            S.update(status="done" if text else "failed", ended=time.time()); self.save()
        except Exception as e:
            self.s.update(status="failed", error=str(e)[:300]); self.save()

    def _column(self, k, threads):
        [t.join() for t in threads]
        pt = self.s["parts"][k]
        done = [self.s["players"][i] for i in pt["workers"] if self.s["players"][i]["state"] == "done"]
        if not done: pt["sum"] = "failed"; self.save(); return
        if len(pt["workers"]) == 1: pt["result"] = done[0]["answer"]; self.save(); return
        pt["sum"] = "running"; self.save()
        work = "\n\n".join("=== Agent %d (%s) ===\n%s" % (j + 1, p["tool"], p["answer"]) for j, p in enumerate(done))
        with self.sem:
            text, err = _run("claude", SUMMARY.format(q=self.s["q"], title=pt["title"], task=pt["task"], work=work),
                             os.path.join(self.dir, self.id, "s%d" % k), JUDGE_SECS, self.ctx)
        pt.update(sum="done" if text else "failed", summary=text, sum_error=err, result=text or done[0]["answer"]); self.save()

    def _work(self, p):
        part = self.s["parts"][p["part"]]
        with self.sem:
            p["state"] = "running"; self.save(); t0 = time.time()
            d = os.path.join(self.dir, self.id, "w%d" % p["i"])
            w = self._copy(p, d)
            text, err = _run(p["tool"], WORK.format(q=self.s["q"], title=part["title"], task=part["task"]), d, ANSWER_SECS, self.ctx, w)
        p.update(state="done" if text else "failed", answer=text, error=err, secs=round(time.time() - t0)); self.save()


def start_team(home, q, parts, tries, thread, ctx="", cwd=None):
    if not (1 <= parts <= 10 and 1 <= tries <= 10) or parts * tries < 2: raise ValueError("pick at least 2 agents")
    if parts * tries > MAX_TEAM: raise ValueError("more than %d agents needs the Mac mini or cloud computers, which isn't built yet" % MAX_TEAM)
    return Team(home, q, parts, tries, thread, ctx, _project(cwd)).start()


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
        nd.update(state="done" if text else "failed", answer=text, error=err, secs=round(time.time() - t0)); self.save()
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
            jd.update(state="done", answer="Only one build finished; it wins."); built[0]["won"] = True; return self.finish(built[0]["answer"], jd["answer"])
        swap = random.random() < 0.5; x, y = (built[1], built[0]) if swap else (built[0], built[1])
        text = self.step(jd, FINAL_PICK.format(q=q, a=x["answer"], b=y["answer"]), "judge", JUDGE_SECS)
        pick = re.search(r"WINNER:\s*([AB])", text or ""); why = re.search(r"WHY:\s*(.+)", text or "")
        w = (x if pick.group(1) == "A" else y) if pick else built[0]
        w["won"] = True; self.finish(w["answer"], (why.group(1).strip() if why else "judge gave no verdict; the first build went on")[:300])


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
        self.finish(self.step(g, GATHER.format(q=q, work=work), "gather"))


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
        self.finish(cur)


FLOWS = {"funnel": (Funnel, (4, 8)), "map": (Map, (4, 8, 16)), "critic": (Critic, (2, 3, 4))}


def start_flow(home, kind, q, n, thread, ctx="", cwd=None):
    cls, sizes = FLOWS[kind]
    if n not in sizes: raise ValueError("size must be one of %s" % (sizes,))
    return cls(home, q, n, thread, ctx, _project(cwd)).start()
