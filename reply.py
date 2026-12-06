"""Write Claude's next reply to the questions page, keeping history.

usage: steer reply <json-file with {you, reply, thread?, threads?, main?, later?, questions?, keep_questions?, needs_chat?}>
thread: id of the conversation this reply belongs to (default: the last reply's). Each thread keeps its own current reply,
        questions and needs_chat, so several Claude sessions can share the page: each writes only its own thread.
threads: {id: {"t": "label", "main": {...}}} merged into the stored thread. keep_needs_chat: 1 keeps this thread's amber strip.

later: [{"t": "thing parked", "why": "...", "at": "2026-12-05"}], shown in the sidebar as "Not the main thing" (he can reorder, remove, add, or promote one to main); carried over between replies. When he sends "NOT THE MAIN THING, in his order:", send back exactly that list in that order.

needs_chat: "what needs a yes typed in the terminal" (amber strip on the page). Page answers never authorize
            pushes, deploys, sends, deletes, spending or long runs.

main: {"t": "the one main thing", "next": "next step", "why": "why it matters"}. Pinned at the top of the page.
      Carried over from the previous reply when left out, so set it once and change it only on purpose.
Each question may carry "main": 0 to mark it a side thing (folded away under "Side things"). Default is main.

Question shape (both work):
  {"id","t","why", "multi"?:1, "rate"?: 0 off · 1 on · ["5 words, low→high"] (default: on for 3+ options),
   "o":[ ["Label","desc",recommended?,"<optional picture html>"],             # legacy
         {"label","desc","rec":true,"fields":[["Pain","…"],["Price","…"]],     # structured, preferred
          "pic":"<optional html>","picFixed":false} ]}

The file is validated first and written atomically, so the page never reads a half-written reply.
"""
import json, os, sys, tempfile, time

OUT = os.path.join(os.path.expanduser(os.environ.get("STEER_HOME", "~/.steer")), "claude-out.json")


def fail(msg):
    sys.exit('reply.py: ' + msg)


def check(questions):
    seen = set()
    for i, q in enumerate(questions):
        if not isinstance(q, dict):
            fail(f'question {i} is not an object')
        qid = str(q.get('id') or '')
        if not qid:
            fail(f'question {i} has no id')
        if qid in seen:
            fail(f'duplicate question id {qid!r}')
        seen.add(qid)
        if not (q.get('t') or q.get('title')):
            fail(f'question {qid!r} has no title (t)')
        opts = q.get('o') or q.get('options') or []
        if not opts:
            fail(f'question {qid!r} has no options (o)')
        labels = set()
        for j, o in enumerate(opts):
            lab = o[0] if isinstance(o, list) and o else (o.get('label') if isinstance(o, dict) else None)
            if not lab:
                fail(f'question {qid!r} option {j} has no label')
            if lab in labels:
                fail(f'question {qid!r} has two options labelled {lab!r} (answers are keyed by label)')
            labels.add(lab)


def project_id(path):
    """Claude Code's folder name for a working directory: every / and _ becomes -."""
    return path.replace('/', '-').replace('_', '-').replace('.', '-')


def main():
    if len(sys.argv) != 2:
        fail('usage: reply.py <file.json>')
    new = json.load(open(sys.argv[1]))
    if not isinstance(new, dict) or not new.get('reply'):
        fail('the file needs at least {"reply": "..."}')
    import fcntl
    lock = open(OUT + '.lock', 'w'); fcntl.flock(lock, fcntl.LOCK_EX)  # several Claude sessions may write at once
    try:
        cur = json.load(open(OUT))
    except Exception:
        cur = {}
    threads = dict(cur.get('threads') or {})
    # one-time upgrade: the old single "current" becomes its thread's current
    if cur.get('reply') and not any('cur' in t for t in threads.values() if isinstance(t, dict)):
        t0 = cur.get('thread', 'main'); threads.setdefault(t0, {'t': t0})
        threads[t0]['cur'] = {'v': cur.get('v'), 'at': cur.get('at', ''), 'you': cur.get('you', ''), 'reply': cur['reply'],
                              'questions': cur.get('questions', []), 'needs_chat': cur.get('needs_chat')}
    thread = str(new.get('thread') or cur.get('thread', 'main'))
    for k, v in (new.get('threads') or {}).items():  # rename / set a thread's main thing (merged, cur kept)
        threads[k] = {**threads.get(k, {}), **v}
    th = threads.setdefault(thread, {'t': thread})
    th.setdefault('project', new.get('project') or project_id(os.getcwd()))
    prev = th.get('cur') or {}
    hist = cur.get('history', [])
    if prev.get('reply'):
        hist.insert(0, {'at': prev.get('at', ''), 'you': prev.get('you', ''), 'reply': prev['reply'], 'thread': thread, 'v': prev.get('v')})
    if 'questions' in new:
        qs = new['questions']
    elif new.get('keep_questions'):
        qs = prev.get('questions', [])
    else:
        qs = []
    check(qs)
    for q in qs:
        if isinstance(q, dict): q['thread'] = thread
    main_ = new.get('main', cur.get('main'))
    if thread != 'main' and 'main' in new:  # a thread's own main thing lives on the thread
        th['main'] = new['main']; main_ = cur.get('main')
    later = new.get('later', cur.get('later', []))
    if main_ is not None and not (isinstance(main_, dict) and main_.get('t')):
        fail('main must be {"t": "...", "next"?: "...", "why"?: "..."}')
    v = time.time_ns(); at = time.strftime('%H:%M')
    th['cur'] = {'v': v, 'at': at, 'you': new.get('you', ''), 'reply': new['reply'], 'questions': qs,
                 'needs_chat': str(new['needs_chat']) if new.get('needs_chat') else (prev.get('needs_chat') if new.get('keep_needs_chat') else None)}
    allq = [q for t in threads.values() if isinstance(t, dict) for q in (t.get('cur') or {}).get('questions', [])]
    d = {'v': v, 'at': at, 'you': th['cur']['you'], 'reply': th['cur']['reply'],
         'questions': allq, 'history': hist[:120], 'main': main_, 'later': later, 'thread': thread, 'threads': threads}
    nc = [t['cur']['needs_chat'] for t in threads.values() if isinstance(t, dict) and (t.get('cur') or {}).get('needs_chat')]
    if nc: d['needs_chat'] = nc[0]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(OUT), prefix='.claude-out.', suffix='.json')
    with os.fdopen(fd, 'w') as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, OUT)  # atomic: the page sees the old file or the new one, never half
    print(f'ok: thread {thread}, {len(qs)} question(s), v={v}')


if __name__ == '__main__':
    main()
