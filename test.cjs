// Smoke test for the Main Thing page. Run after any change to mainthing.html: mainthing test
//   (needs the Main Thing server running: mainthing start)
// Writes a temporary fixture into ~/.mainthing and removes it.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const fs = require('fs');
const HOME = process.env.MAINTHING_HOME || require('os').homedir() + '/.mainthing';
const FIX = HOME + '/.qtest.json';
const URL = 'http://127.0.0.1:' + (process.env.MAINTHING_PORT || 7878) + '/?src=.qtest.json';
const long = 'Long text that must never be cut off. '.repeat(30);
function fixture(v, extra) {
  return {
    v, at: '00:00', you: 'test request', reply: '<b>Test reply</b>', main: { t: 'Test main thing', next: 'do X', why: 'because' },
    questions: [
      { id: 'legacy', t: 'Legacy pictures', why: 'old array options', o: [
        ['Terminal', 'fixed frame', true, '<div class="term"><b>$</b> npm test</div>'],
        ['Text card', 'free text', false, '<div style="padding:12px"><b>Title</b><p>' + long + '</p></div>'] ] },
      { id: 'structured', t: 'Structured fields', why: 'multi + rate', multi: 1, rate: 1, o: [
        { label: 'Stock researchers', desc: 'analysts', rec: true, fields: [['Pain', long], ['Price', '$49–199/mo']] },
        { label: 'Academics', desc: 'labs', fields: { Pain: 'queue', Reach: 'r/PhD' } } ] },
      { id: 'norate', t: 'No rating', rate: 0, main: 0, o: [['Yes', 'go'], ['No', 'stop']] },
      ...(extra || []),
    ], history: [{ at: '00:00', you: 'earlier', reply: 'earlier reply' }],
  };
}
(async () => {
  const fails = [];
  const ok = (c, m) => { if (!c) fails.push(m); };
  fs.writeFileSync(FIX, JSON.stringify(fixture(1)));
  const b = await chromium.launch();
  try {
    for (const scheme of ['light', 'dark']) {
      for (const width of [1400, 390]) {
        const p = await b.newPage({ viewport: { width, height: 900 } });
        await p.emulateMedia({ colorScheme: scheme });
        const errs = []; p.on('pageerror', e => errs.push(e.message));
        await p.goto(URL); await p.waitForSelector('#q-structured .o');
        ok(errs.length === 0, `${scheme}/${width}: page errors ${errs.join(' | ')}`);
        ok(await p.locator('.q .o').count() === 6, `${scheme}/${width}: expected 6 option cards`);
        // nothing that holds words may be clipped
        const clipped = await p.evaluate(() => [...document.querySelectorAll('.o .head, .o .fields, .o .desc, .o .rate, .o .acts, .o')]
          .filter(e => e.scrollHeight > e.clientHeight + 2 || e.scrollWidth > e.clientWidth + 2).length);
        ok(clipped === 0, `${scheme}/${width}: ${clipped} clipped text blocks`);
        ok(await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), `${scheme}/${width}: horizontal scroll`);
        ok(await p.locator('#q-norate .rate').count() === 0, `${scheme}/${width}: rate:0 still shows rating`);
        ok(await p.locator('#sidelist #q-norate').count() === 1 && await p.locator('#list #q-norate').count() === 0, `${scheme}/${width}: side question not folded away`);
        ok((await p.textContent('#mtitle')) === 'Test main thing', `${scheme}/${width}: main thing not shown`);
        ok(await p.evaluate(() => { const r = document.querySelector('.mainbar').getBoundingClientRect(); return r.top === 0 && r.height < 150; }), `${scheme}/${width}: main bar not pinned/compact`);
        await p.close();
      }
    }
    // answers survive a reload and a new reply that keeps the question; vanish when the question goes
    const p = await b.newPage({ viewport: { width: 1200, height: 900 } });
    const errs = []; p.on('pageerror', e => errs.push(e.message));
    await p.goto(URL); await p.waitForSelector('#q-structured .o');
    await p.click('#q-structured .o[data-i="0"] .rate button[data-r="5"]');
    await p.click('#q-structured .o[data-i="1"] .acts .pick');
    await p.click('#q-legacy .o[data-i="1"] .acts .x');
    await p.click('#q-legacy .park');
    ok(await p.locator('#sidelist #q-legacy').count() === 1, 'park did not move the question to side things');
    await p.click('#medit'); await p.keyboard.type('New main'); await p.keyboard.press('Enter');
    ok((await p.textContent('#mtitle')) === 'New main' && await p.locator('#mchg:not([hidden])').count() === 1, 'editing the main thing failed');
    await p.reload(); await p.waitForSelector('#q-structured .o');
    ok(await p.locator('#sidelist #q-legacy').count() === 1, 'parked question came back after reload');
    ok((await p.textContent('#mtitle')) === 'New main', 'edited main thing lost after reload');
    await p.click('#side>summary'); await p.click('#sidelist #q-legacy .park');
    ok(await p.locator('#q-structured .o[data-i="0"].r5').count() === 1, 'rating lost after reload');
    ok(await p.locator('#q-structured .o[data-i="1"].sel').count() === 1, 'pick lost after reload');
    // new reply: options reordered, same labels -> answers follow the label, not the position
    const f2 = fixture(2); f2.questions[1].o.reverse(); fs.writeFileSync(FIX, JSON.stringify(f2));
    await p.waitForTimeout(3600);
    ok(await p.locator('#q-structured .o[data-i="1"].r5').count() === 1, 'rating did not follow its option after reorder');
    ok(await p.locator('#q-legacy .o[data-i="1"].ruled').count() === 1, 'rule-out lost after new reply');
    // half-written file must not break the page
    fs.writeFileSync(FIX, '{"v":3,"questions":[');
    await p.waitForTimeout(3600);
    ok(await p.locator('#q-structured .o').count() === 2, 'half-written file broke the page');
    ok(await p.locator('#status.bad').count() === 1, 'status did not show the bad read');
    const f4 = fixture(4); f4.questions = f4.questions.filter(q => q.id !== 'structured'); fs.writeFileSync(FIX, JSON.stringify(f4));
    await p.waitForTimeout(3600);
    const saved = await p.evaluate(() => JSON.parse(localStorage.getItem('claude-questions-v2') || '{}'));
    ok(!saved.structured && !!saved.legacy, 'answers of a removed question were not dropped, or kept ones were');
    ok(errs.length === 0, 'page errors during updates: ' + errs.join(' | '));
    await p.evaluate(() => localStorage.removeItem('claude-questions-v2'));
  } finally {
    await b.close(); try { fs.unlinkSync(FIX); } catch (e) {}
  }
  if (fails.length) { console.log('FAIL\n- ' + fails.join('\n- ')); process.exit(1); }
  console.log('PASS: rendering (light/dark, desktop/phone), no clipping, answers keyed by label, survives reload, reorder, half-written file, removed question');
})();
