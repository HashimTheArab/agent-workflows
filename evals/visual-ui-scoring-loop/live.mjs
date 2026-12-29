#!/usr/bin/env node
// Runs ui-gate.mjs against small pages in real Chromium. Every page names the exact rules it must fail, so both a
// missed defect and a false alarm show up. CI has no browser; run this after changing the gate:
//
//   UI_GATE_DEPS=<directory with playwright and @axe-core/playwright> node evals/visual-ui-scoring-loop/live.mjs
import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const GATE = fileURLToPath(new URL('../../plugins/engineering-workflows/skills/visual-ui-scoring-loop/scripts/ui-gate.mjs', import.meta.url));
const DEPS = process.env.UI_GATE_DEPS && path.resolve(process.env.UI_GATE_DEPS);
if (!DEPS) { console.error('set UI_GATE_DEPS to a directory with playwright and @axe-core/playwright installed'); process.exit(2); }

const CSS = `*{box-sizing:border-box}body{margin:0;font:16px/1.5 sans-serif;color:#111;background:#fff}main{padding:16px}
button,.btn{display:inline-flex;align-items:center;justify-content:center;min-height:48px;min-width:48px;padding:0 16px;margin:0;border:1px solid #124;border-radius:8px;background:#124;color:#fff;font:inherit}
#v{font-size:40px;margin:0}:focus-visible{outline:3px solid #06f;outline-offset:2px}`;
const doc = (body, { css = '', head = '<meta name="viewport" content="width=device-width,initial-scale=1">' } = {}) =>
  `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Fixture</title>${head}<style>${CSS}${css}</style></head><body>${body}</body></html>`;
const main = (body, options) => doc(`<main><h1>Report</h1><p id="v">1,284</p>${body}</main>`, options);
const rows = (n) => Array.from({ length: n }, (_, i) => `<a class="row" href="/r${i}">Row ${i}</a>`).join('');
const ROW = '.row{display:flex;align-items:center;min-height:56px}';
const HIDE = 'position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)';

// Valid pages. None may fail anything.
const good = {
  'plain': { html: main(`<button>Export</button>${rows(30)}`, { css: ROW }) },
  'sticky header with scroll padding': { html: doc(`<header><a class="btn" href="/">Home</a></header><main><h1>Report</h1><p id="v">1,284</p>${rows(40)}</main>`, { css: `${ROW}html{scroll-padding:80px 0}header{position:sticky;top:0;height:64px;padding:8px;background:#fff;z-index:2}` }) },
  'smooth scrolling': { html: main(rows(60), { css: `${ROW}html{scroll-behavior:smooth}` }) },
  'strict CSP': { html: main('<button>Export</button>'), headers: { 'content-security-policy': "default-src 'none'; style-src 'unsafe-inline'" } },
  'native dialog': { html: main('<button onclick="d.showModal()">Open</button><dialog id="d" aria-label="Export"><p>Pick a format</p><button>CSV</button><button>PDF</button></dialog>'), act: (p) => p.getByRole('button', { name: 'Open' }).click(), primary: null },
  'library dialog with focus guards': { primary: null, html: doc(`<span data-guard tabindex="0" aria-hidden="true" style="opacity:0;position:fixed;pointer-events:none"></span><main aria-hidden="true" inert><h1>Report</h1><p id="v">1,284</p><button>Behind</button></main>
    <div aria-hidden="true" style="position:fixed;inset:0;background:#0008"></div><div role="dialog" aria-label="Export" tabindex="-1" style="position:fixed;top:80px;left:20px;width:260px;padding:16px;background:#fff"><h2>Export</h2><button>CSV</button> <button>PDF</button></div><span data-guard tabindex="0" style="opacity:0;position:fixed;pointer-events:none"></span>`) },
  'open menu over the page': { primary: null, html: main(`<button id="t">More</button><div role="menu" aria-label="More" style="position:absolute;top:120px;left:16px;width:240px;background:#fff;border:1px solid #888;z-index:3"><div role="menuitem" tabindex="-1" class="row">Rename</div><div role="menuitem" tabindex="-1" class="row">Archive</div></div><p>Body copy that sits below the menu.</p>${rows(4)}`, { css: ROW }), act: (p) => p.getByRole('menuitem', { name: 'Rename' }).focus() },
  'custom checkbox in a label': { html: main(`<label style="display:flex;align-items:center;gap:8px;min-height:48px"><button role="checkbox" aria-checked="false" aria-labelledby="l" style="min-height:0;min-width:0;width:20px;height:20px;padding:0"></button><input type="checkbox" aria-hidden="true" tabindex="-1" style="position:absolute;opacity:0;pointer-events:none"><span id="l">Include drafts</span></label>`) },
  'radio group': { html: main('<fieldset><legend>Size</legend><label class="row"><input type="radio" name="s" checked> Small</label><label class="row"><input type="radio" name="s"> Large</label></fieldset>', { css: ROW }) },
  'dense desktop table': { html: main('<table><tr><td>Acme</td><td><button class="s">Edit</button></td></tr><tr><td>Globex</td><td><button class="s">Edit</button></td></tr></table>', { css: '@media (min-width:768px){.s{min-height:32px;padding:0 12px}}' }) },
  'links in sentences': { html: main('<p>Totals refresh hourly; <a href="/how">read how they are counted</a>.</p><ul><li>Prices exclude tax, as the <a href="/tax">tax guide</a> explains.</li></ul><label class="row"><input type="checkbox"> <span>I agree to the <a href="/terms">terms</a></span></label>', { css: '.row{display:inline-flex;align-items:center;gap:8px;min-height:48px}' }) },
  'tight headline and intended truncation': { html: main(`<h2 style="font-size:48px;line-height:1;overflow:hidden">Quarter</h2><div style="width:240px;overflow:hidden"><p style="width:200px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">A long name that ends in an ellipsis on purpose</p></div><p style="width:200px;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden">Two lines of a longer description, and then the rest is clamped on purpose.</p><span style="${HIDE}">For screen readers</span><div style="height:0;overflow:hidden">Closed panel</div>`) },
  'app shell with an inner scroll area': { html: doc(`<div style="height:100vh;overflow:hidden"><main tabindex="0" style="height:100%;overflow:auto"><h1>Report</h1><p id="v">1,284</p>${rows(30)}</main></div>`, { css: `html,body{height:100%}${ROW}` }) },
  'app shell pane with a sticky header': { html: doc(`<main tabindex="0" style="height:100vh;overflow:auto;padding:0"><header>Bar</header><h1>Report</h1><p id="v">1,284</p>${rows(30)}</main>`, { css: `html,body{height:100%}${ROW}main{scroll-padding:80px 0}header{position:sticky;top:0;height:64px;background:#fff;z-index:2}` }) },
  'main value with words for screen readers': { html: doc(`<main><h1>Report</h1><p id="v"><span style="${HIDE};white-space:nowrap">Total this month: </span>1,284</p></main>`) },
  'endless feed': { html: main(`<div id="f">${rows(10)}</div>`, { css: ROW }), script: 'let n=10;addEventListener("scroll",()=>{if(n<400&&scrollY+innerHeight>document.body.scrollHeight-200){for(let i=0;i<5;i++){n++;f.insertAdjacentHTML("beforeend","<p>Older entry</p>")}}})' },
  'unreadable imported stylesheet': { html: main('<button>Export</button>', { css: '' }).replace('<style>', '<style>@import url("http://localhost:PORT/other.css");</style><style>@media (400px <= width <= 505px){h1{color:#222}}') },
  'shadow DOM': { html: main('<x-b></x-b>'), script: 'customElements.define("x-b",class extends HTMLElement{connectedCallback(){this.attachShadow({mode:"open"}).innerHTML="<style>button{min-height:48px;min-width:80px}@media (min-width:871px){button{color:#111}}</style><button>Save</button>"}})' },
  'copy blocked and reported': { html: main('<button onclick="navigator.clipboard.writeText(1).then(()=>s.textContent=`Copied`,()=>s.textContent=`Copy failed`)">Copy</button><p id="s" role="status"></p>'), script: 'navigator.clipboard.writeText=()=>Promise.reject(new Error("denied"))', act: (p) => p.getByRole('button').click(), verify: async ({ page }) => { if (await page.getByText('Copied').count()) throw new Error('says Copied after a refusal'); } },
  'late data in reserved space': { html: doc('<main><h1>Report</h1><p id="v" style="min-height:60px"></p><p>Below</p></main>'), api: true, ready: '#v:not(:empty)', script: 'fetch("/api/total").then(r=>r.json()).then(d=>{v.textContent=d.total})' },
  'short and Japanese sentences': { html: main('<p>See <a href="/d">details</a>.</p><p lang="ja">詳細は<a href="/j">こちら</a>をご覧ください。</p>') },
  'arrow-key widgets and duplicate links': { html: main(`<div role="tablist" aria-label="Range"><button role="tab" aria-selected="true" tabindex="0">Week</button><button role="tab" aria-selected="false" tabindex="-1">Month</button></div>
    <div role="toolbar" aria-label="Format"><button tabindex="0">Bold</button><button tabindex="-1">Italic</button></div>
    <div><input role="combobox" aria-expanded="false" aria-label="City" style="height:48px"><button type="button" tabindex="-1" aria-label="Show cities" aria-haspopup="listbox" aria-expanded="false">v</button></div>
    <form><input id="qty" type="number" aria-label="Quantity" style="height:48px"><button type="button" tabindex="-1" aria-label="More" aria-controls="qty">+</button><button>Save</button></form>
    <a class="btn" href="/r1" tabindex="-1">Photo</a> <a class="btn" href="/r1">Report 1</a>`) },
  'custom combobox, listbox and slider': { html: main(`<div role="combobox" aria-expanded="true" aria-controls="cities" aria-label="City"><input aria-label="City" aria-controls="cities" style="height:48px"></div>
    <div id="cities" role="listbox" tabindex="-1" aria-label="Cities" style="position:absolute;top:230px;left:16px;width:200px;background:#fff;border:1px solid #888;z-index:3"><div role="option" aria-selected="true" class="row">Oslo</div><div role="option" aria-selected="false" class="row">Rome</div></div>
    <div role="listbox" tabindex="0" aria-label="Size" style="margin-top:140px"><div role="option" aria-selected="true" class="row">Small</div><div role="option" aria-selected="false" class="row">Large</div></div>
    <div role="slider" tabindex="0" aria-label="Volume" aria-valuenow="4" aria-valuemin="0" aria-valuemax="9" style="width:48px;height:48px;border-radius:50%;background:#124"></div>`, { css: ROW }) },
  'open popover with a dialog role': { html: main(`<button aria-expanded="true" aria-controls="pop">Filter</button>${rows(3)}<div id="pop" role="dialog" aria-label="Filter" style="position:absolute;top:200px;left:16px;width:260px;padding:16px;background:#fff;border:1px solid #888"><button>Apply</button></div>`, { css: ROW }) },
  'bars with room made for them': { html: doc(`<header>Bar</header><main><h1>Report</h1><p id="v">1,284</p>${rows(20)}<p>Last line</p></main><footer class="foot">Total 1,284</footer>`, { css: `${ROW}html{scroll-padding:80px 0}body{padding:64px 0 72px}header,.foot{position:fixed;left:0;right:0;height:64px;padding:8px 16px;background:#fff}header{top:0}.foot{bottom:0}` }) },
  'clipped hero under a sticky header': { html: doc(`<header><a class="btn" href="/">Home</a></header><main><section class="hero"><h1>Report</h1><p id="v">1,284</p><button>Export</button><div class="glow"></div><div class="slides"><a class="btn" href="/s1">One</a><a class="btn" href="/s2" aria-hidden="true" tabindex="-1">Two</a></div></section>${rows(20)}</main>`,
    { css: `${ROW}html{scroll-padding:80px 0}header{position:sticky;top:0;height:64px;padding:8px;background:#fff;z-index:2}.hero{height:340px;overflow:hidden}.glow{height:20px}.slides{display:flex;width:200px;overflow:hidden}.slides a{flex:none;width:200px}.hero::after{content:"";display:block;height:900px}` }) },
  'refresh fails after a good load': { html: doc('<main><h1>Report</h1><p id="v" style="min-height:60px"></p><button onclick="load()">Refresh</button><p id="s" role="status" style="min-height:24px"></p></main>'), ready: '#v:not(:empty)', script: 'function load(){fetch("/api/total").then(r=>r.ok?r.json():Promise.reject()).then(d=>{v.textContent=d.total},()=>{s.textContent="Refresh failed. Showing the last total."})}load()',
    routes: { '**/api/total': (route, { call }) => (call === 1 ? route.fulfill({ json: { total: '1,284' } }) : route.fulfill({ status: 500 })) }, act: (p) => p.getByRole('button').click(), verify: async ({ page }) => { if (!(await page.getByText('Refresh failed').count()) || !(await page.getByText('1,284').count())) throw new Error('lost the old total'); } },
  'loading state': { html: doc('<main><h1>Report</h1><p id="v">Loading</p></main>'), pending: true, routes: { '**/api/total': () => {} }, script: 'fetch("/api/total")' },
  'calm under reduced motion': { html: main('<div class="spin"></div>', { css: '@keyframes s{to{transform:rotate(1turn)}}@keyframes f{50%{opacity:.4}}.spin{width:20px;height:20px;border:2px solid #124;animation:s 1s infinite}@media (prefers-reduced-motion:reduce){.spin{animation:f 1s infinite}}' }) },
};

// Broken pages. `fails` lists every rule that must fail; `at` tests the widths each one was seen at.
const bad = {
  'text on text': { fails: ['overlap'], html: main('<div style="position:relative;height:60px"><span style="position:absolute;left:0;top:0">Revenue this month</span><span style="position:absolute;left:60px;top:4px">Refunds pending</span></div>') },
  'columns collide only above 1100px': { fails: ['overlap'], at: (w) => w.includes(1101) && !w.includes(1100) && !w.includes(1440), diagnostic: true, html: main('<div class="two"><div class="a">Quarterly revenue by region</div><div class="b">Quarterly refunds by region</div></div>', { css: '.a{white-space:nowrap}@media (min-width:1101px){.two{position:relative;height:40px}.a{position:absolute;left:0;font-size:40px}.b{position:absolute;right:0;width:760px;font-size:40px;white-space:nowrap}}' }) },
  'text spills into the next grid column': { fails: ['overlap'], at: (w) => w.includes(1101) && !w.includes(1100), html: main('<div class="g"><p>Quarterly revenue by region</p><p>Refunds pending</p></div>', { css: '@media (min-width:1101px){.g{display:grid;grid-template-columns:160px 1fr}.g p{white-space:nowrap}}' }) },
  'fixed header over the title': { fails: ['overlap'], html: doc(`<header>Bar</header><main><h1>Report</h1><p id="v">1,284</p>${rows(20)}</main>`, { css: `${ROW}html{scroll-padding:80px 0}h1{margin:0}header{position:fixed;top:0;left:0;right:0;height:52px;background:#fff}` }) },
  'fixed bar over the last line': { fails: ['overlap'], html: main(`${rows(20)}<p>Last line</p><div class="foot"></div>`, { css: `${ROW}html{scroll-padding:0 0 80px}main{padding-bottom:0}.foot{position:fixed;left:0;right:0;bottom:0;height:44px;background:#eee}` }) },
  'cookie banner over the footer': { fails: ['hit', 'overlap'], html: main(rows(20), { css: `${ROW}html{scroll-padding:0 0 220px}` }).replace('</body>', '<footer><a class="btn" href="/p">Privacy</a><p>Company registration details</p></footer><div role="dialog" aria-label="Cookies" style="position:fixed;left:0;right:0;bottom:0;height:200px;padding:16px;background:#fff;border-top:1px solid"><button>Accept</button></div></body>') },
  'main value hidden by a short box': { fails: ['fold'], html: doc('<main><h1>Report</h1><p id="v" style="height:10px;overflow:hidden">1,284</p></main>') },
  'main value ends in an ellipsis': { fails: ['fold'], html: doc('<main><h1>Report</h1><p id="v" style="width:120px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">1,284,507,332</p></main>') },
  'sliced main value': { fails: ['clip', 'fold'], html: doc('<main><h1>Report</h1><p id="v" style="font-size:48px;height:36px;line-height:1.5;overflow:hidden">1,284</p></main>') },
  'paragraph cut mid-line': { fails: ['clip'], html: main('<div style="width:200px;height:58px;overflow:hidden">These words run on for several lines and the box stops in the middle of one of them.</div>') },
  'text cut by a box around a scroll area': { fails: ['clip'], html: main('<div style="height:36px;overflow:hidden"><div style="height:200px;overflow:auto"><div>First line</div><div>Second line</div><div>Third line</div></div></div>') },
  'main value below the fold': { fails: ['fold'], html: doc('<main><h1>Report</h1><div style="height:900px"></div><p id="v">1,284</p></main>') },
  'cookie banner over the main value': { fails: ['fold', 'overlap'], html: main('<p>Body</p>').replace('</main>', '</main><div role="dialog" aria-label="Cookies" style="position:fixed;inset:0 0 auto;height:220px;padding:16px;background:#fff;border:1px solid"><button>Accept</button></div>') },
  'small buttons on touch': { fails: ['target'], at: (w) => w.every((x) => x < 768), html: main('<button class="s">Edit</button>', { css: '@media (pointer:coarse){.s{min-height:20px;height:20px}}' }) },
  'small custom slider on touch': { fails: ['target'], at: (w) => w.every((x) => x < 768), html: main('<div role="slider" tabindex="0" aria-label="Volume" aria-valuenow="4" aria-valuemin="0" aria-valuemax="9" style="width:32px;height:32px;background:#124"></div>') },
  'crowded small buttons on desktop': { fails: ['target'], at: (w) => w.includes(1440), html: main('<div style="display:flex"><button class="s" aria-label="Up"></button><button class="s" aria-label="Down"></button></div>', { css: '.s{min-height:0;min-width:0;width:16px;height:16px;padding:0}' }) },
  'closed modal left in the page': { fails: ['target'], at: (w) => w.every((x) => x < 768), html: main('<button class="s">Edit</button>', { css: '.s{min-height:32px}' }).replace('</main>', '</main><div role="dialog" aria-modal="true" aria-label="Export" style="position:fixed;inset:0;opacity:0;pointer-events:none"><button tabindex="-1">CSV</button></div>') },
  'small footer link': { fails: ['target'], at: (w) => w.every((x) => x < 768), html: main('<p>End</p>').replace('</body>', '<footer><p>All rights reserved by the company <a href="/p">Privacy</a></p></footer></body>') },
  'small skip link': { fails: ['target'], at: (w) => w.includes(390), html: main('<p>Body</p>', { css: '.k{position:absolute;top:-90px;left:0}.k:focus{top:0}' }).replace('<main>', '<a class="k" href="#v">Skip</a><main>') },
  'level 4 range query': { fails: ['overflow'], at: (w) => w.includes(701) && w.includes(640) && !w.includes(702) && !w.includes(639), html: main('<div class="w">Wide</div>', { css: '@media (640px <= width <= 701px){.w{width:900px}}' }) },
  'breakpoint in a phone-only stylesheet': { fails: ['overflow'], at: (w) => String(w) === '553', html: main('<div class="w">Wide</div>'), script: 'if(matchMedia("(pointer:coarse)").matches)document.head.insertAdjacentHTML("beforeend","<style>@media (width:553px){.w{width:900px}}</style>")' },
  'breakpoint written with calc()': { fails: ['overflow'], at: (w) => String(w) === '535,536', html: main('<div class="w">Wide</div>', { css: '@media (min-width:calc(30em + 55px)) and (max-width:calc(30em + 56px)){.w{width:900px}}' }) },
  'no viewport meta': { fails: ['overflow'], at: (w) => w.every((x) => x < 768), html: main('<button>Export</button>', { head: '' }) },
  'late banner pushes content': { fails: ['cls'], api: true, at: (w) => [320, 390, 640, 1440].every((x) => w.includes(x)), html: doc('<main><div id="b"></div><h1>Report</h1><p id="v">1,284</p><div style="height:400px">Chart</div></main>'), script: 'fetch("/api/total").then(r=>r.json()).then(()=>{b.style.height="300px"})' },
  'Tab does nothing': { fails: ['keyboard'], html: main('<button>One</button> <button>Two</button>'), script: 'addEventListener("keydown",e=>{if(e.key==="Tab")e.preventDefault()},true)' },
  'button left out of the Tab order': { fails: ['keyboard'], html: main('<button>One</button> <button tabindex="-1">Two</button> <button>Three</button>') },
  'Save beside a number field left out of the Tab order': { fails: ['keyboard'], html: main('<form><input type="number" aria-label="Quantity" style="height:48px"><button tabindex="-1">Save</button></form>') },
  'keyboard trap': { fails: ['keyboard'], html: main('<button>One</button> <button id="a">Two</button> <button id="c">Three</button> <button>Four</button>'), script: 'c.addEventListener("keydown",e=>{if(e.key==="Tab"&&!e.shiftKey){e.preventDefault();a.focus()}});a.addEventListener("keydown",e=>{if(e.key==="Tab"&&e.shiftKey){e.preventDefault();c.focus()}})' },
  'no focus style': { fails: ['focus'], html: main('<button class="n">One</button> <button>Two</button>', { css: '.n:focus-visible{outline:none}' }) },
  'no focus style at one width': { fails: ['focus'], at: (w) => w.includes(768) && !w.includes(390) && !w.includes(1440), html: main('<button class="n">One</button> <button>Two</button>', { css: '@media (min-width:700px) and (max-width:1000px){.n:focus-visible{outline:none}}' }) },
  'focus lands under a sticky header': { fails: ['focus'], html: doc(`<header>Bar</header><main><h1>Report</h1><p id="v">1,284</p>${rows(40)}</main>`, { css: `${ROW}header{position:sticky;top:0;height:64px;background:#fff;z-index:2}` }) },
  'closed drawer still takes focus': { fails: ['focus'], html: main('<p>Body</p>').replace('</main>', '</main><nav aria-label="Side" style="position:fixed;top:0;left:-300px;width:280px;height:100vh"><button>Settings</button></nav>') },
  'overlapping buttons': { fails: ['hit'], html: main('<div style="display:flex"><button style="width:120px">One</button><button style="width:120px;margin-left:-20px">Two</button></div>') },
  'script marquee ignores reduced motion': { fails: ['motion'], html: main('<div style="overflow:hidden"><div id="q" aria-hidden="true" style="width:40px;height:20px;background:#124"></div></div>'), script: 'let x=0;(function t(){x=(x+2)%200;q.style.marginLeft=x+"px";requestAnimationFrame(t)})()' },
  'margin shimmer ignores reduced motion': { fails: ['motion'], html: main('<div class="m"></div>', { css: '@keyframes m{to{margin-left:60px}}.m{width:20px;height:20px;background:#124;animation:m 1s infinite}' }) },
  'background shimmer on a hash route': { fails: ['motion'], hash: '#/report', html: main('<div class="m"></div>', { css: '@keyframes m{to{background-position:200px 0}}.m{width:200px;height:20px;background:linear-gradient(90deg,#ccc,#eee,#ccc) 0 0/200px;animation:m 1s infinite}' }) },
  'broken image': { fails: ['image'], html: main('<img src="/missing.png" alt="Chart" width="80" height="80">') },
  'low contrast': { fails: ['axe'], html: main('<p style="color:#bbb">Faint words</p>') },
  'script error': { fails: ['script'], html: main('<p>Body</p>'), script: 'throw new Error("boom")' },
  'script error at one width': { fails: ['script'], at: (w) => String(w) === '768', diagnostic: true, html: main('<p>Body</p>'), script: 'if(innerWidth===768)throw new Error("boom")' },
  'copy blocked but shows Copied': { fails: ['verify'], html: main('<button onclick="navigator.clipboard.writeText(1).catch(()=>{});s.textContent=`Copied`">Copy</button><p id="s" role="status"></p>'), script: 'navigator.clipboard.writeText=()=>Promise.reject(new Error("denied"))', act: (p) => p.getByRole('button').click(), verify: async ({ page }) => { if (await page.getByText('Copied').count()) throw new Error('says Copied after a refusal'); } },
};

// Loads only when contextOptions sends the header and setup() ran first.
const pageData = { html: doc('<main><h1>Report</h1><p id="v">1,284</p><p id="s" style="min-height:24px"></p></main>'), script: 'fetch("/page-data.json").then(r=>r.json()).then(d=>{s.textContent=d.note},()=>{})' };
const pendingLeak = { html: doc('<main><h1>Report</h1><p id="v">Loading</p></main>'), pending: true, script: 'fetch("/api/profile").catch(()=>{})' };
const pendingRefresh = { html: doc('<main><h1>Report</h1><p id="v">Loading</p><button onclick="fetch(`/api/refresh`).catch(()=>{})">Refresh</button></main>'), pending: true, routes: { '**/api/total': () => {} }, script: 'fetch("/api/total")', act: (p) => p.getByRole('button').click() };
const oddQuery = { html: main('<p>Body</p>', { css: '@media (min-width:calc(10vw + 500px)){h1{color:#222}}' }) };
const configured = { header: 'x-fixture', html: main('<button>Export</button>', { css: '@media (prefers-color-scheme:dark){body{background:#111;color:#eee}}' }).replace('<p id="v">1,284</p>', '<p id="v"></p>'), ready: '#v:not(:empty)', script: 'v.textContent=window.fromSetup??"";if(matchMedia("(prefers-color-scheme:dark)").matches)document.head.insertAdjacentHTML("beforeend","<style>@media (min-width:905px){h1{color:#eee}}</style>")' };

const slug = (name) => name.toLowerCase().replace(/[^a-z0-9]+/g, '-');
const pages = new Map(Object.entries({ ...good, ...bad, configured, pageData, pendingLeak, pendingRefresh, oddQuery }).map(([name, f]) => [`/${slug(name)}`, f]));
const server = createServer((request, response) => {
  const page = pages.get(new URL(request.url, 'http://x').pathname);
  if (request.url === '/other.css') return response.writeHead(200, { 'content-type': 'text/css' }).end('@media (min-width:999px){h1{color:#111}}');
  if (request.url === '/page-data.json') return response.writeHead(200, { 'content-type': 'application/json' }).end('{"note":"Static note"}');
  if (!page || (page.header && request.headers[page.header] !== 'yes')) return response.writeHead(404).end();
  const html = page.html.replaceAll('PORT', server.address().port);
  return response.writeHead(200, { 'content-type': 'text/html', ...page.headers }).end(page.script ? html.replace('</body>', `<script>${page.script}</script></body>`) : html);
});
await new Promise((r) => { server.listen(0, '127.0.0.1', r); });

const work = mkdtempSync(path.join(tmpdir(), 'ui-gate-live-'));
const sh = (dir, ...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', ...args], { cwd: dir, stdio: 'pipe' });
const stateSource = (name, f) => `${JSON.stringify(name)}: { path: ${JSON.stringify(`/${slug(name)}${f.hash ?? ''}`)}, ready: ${JSON.stringify(f.ready ?? '#v')}, ${f.primary === null ? 'primary: null, ' : ''}${f.pending ? 'pending: true, ' : ''}` +
  `routes: { ${f.api ? "'**/api/total': { json: { total: '1,284' } }" : Object.entries(f.routes ?? {}).map(([k, v]) => `${JSON.stringify(k)}: ${v}`).join()} }, ${f.act ? `act: ${f.act}, ` : ''}${f.verify ? `verify: ${f.verify}, ` : ''} }`;
const config = (states, extra = '') => `export default { baseURL: 'http://127.0.0.1:${server.address().port}', out: 'out', api: '**/api/**', primary: '#v', now: '2030-01-15T09:41:00Z', deps: ${JSON.stringify(DEPS)}, states: { ${states.join(',\n')} }, ${extra} };`;
// Runs the gate in its own throwaway repository, three at a time.
let running = 0;
const waiting = [];
const run = async (...args) => {
  if (running === 3) await new Promise((r) => { waiting.push(r); }); else running += 1;
  try { return await runOne(...args); } finally { if (waiting.length) waiting.shift()(); else running -= 1; }
};
const runOne = async (label, source, { args = [], before = () => {}, env = {} } = {}) => {
  const dir = path.join(work, slug(label));
  mkdirSync(dir);
  writeFileSync(path.join(dir, 'gate.config.mjs'), source);
  writeFileSync(path.join(dir, '.gitignore'), 'out\n');
  sh(dir, 'init', '-q'); sh(dir, 'add', '-A'); sh(dir, 'commit', '-qm', 'fixture');
  before(dir);
  const child = spawn(process.execPath, [GATE, 'gate.config.mjs', ...args], { cwd: dir, env: { ...process.env, NODE_PATH: '', ...env } });
  let output = '';
  for (const stream of [child.stdout, child.stderr]) stream.on('data', (chunk) => { output += chunk; });
  const exit = await new Promise((r) => { child.on('close', r); });
  const read = (file) => (existsSync(path.join(dir, 'out', file)) ? JSON.parse(readFileSync(path.join(dir, 'out', file), 'utf8')) : null);
  const sums = path.join(dir, 'out/packet/SHA256SUMS');
  return { exit, output, report: read('report.json'), manifest: read('manifest.json'), packet: read('packet/manifest.json'), sums: existsSync(sums) ? readFileSync(sums, 'utf8') : '' };
};

// Pages with media queries run apart from the rest, which then need only the standard widths. Returns both runs merged.
const runAll = async (label, set) => {
  const names = Object.keys(set), wide = names.filter((n) => /@media[^{]*width/.test(set[n].html + set[n].script));
  const runs = await Promise.all([wide, names.filter((n) => !wide.includes(n))].map((group, i) => run(`${label} ${i}`, config(group.map(source)))));
  const both = (pick) => runs.flatMap((r) => pick(r) ?? []);
  return {
    exits: runs.map((r) => r.exit), output: runs.map((r) => r.output).join(''), complete: runs.every((r) => r.report),
    report: { failures: both((r) => r.report?.failures), errors: both((r) => r.report?.errors), warnings: both((r) => r.report?.warnings) },
    manifest: { widths: both((r) => r.manifest?.widths), files: both((r) => r.manifest?.files), diagnostics: both((r) => r.manifest?.diagnostics) },
  };
};

let failed = 0;
const expect = (name, ok, detail = '') => { if (!ok) failed += 1; console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${ok ? '' : `\n     ${detail}`}`); };
const source = (name) => stateSource(name, { ...good, ...bad }[name]);
const suites = {
  valid: async () => {
    const r = await runAll('valid', good);
    for (const name of Object.keys(good)) {
      const hits = r.report.failures.filter((f) => f.state === name), errors = r.report.errors.filter((e) => e.state === name);
      expect(`valid: ${name}`, r.complete && !hits.length && !errors.length, [...errors, ...hits].map((f) => `${f.rule ?? 'error'} ${f.widths ?? ''} ${f.detail}`).slice(0, 4).join('\n     ') || r.output.slice(0, 400));
    }
    expect('valid pages exit 0', String(r.exits) === '0,0', `exits ${r.exits}`);
    expect('breakpoints found beside an unreadable @import and in a shadow root', [399, 400, 505, 506, 870, 871].every((w) => r.manifest.widths.includes(w)), String(r.manifest.widths));
    expect('the unreadable stylesheet is reported', r.report.warnings.some((w) => w.includes('other.css')));
    expect('an inner scroll area is captured in full', r.manifest.files.some((f) => f.state.startsWith('app shell') && f.file.includes('full')));
  },
  broken: async () => {
    const r = await runAll('broken', bad);
    for (const [name, f] of Object.entries(bad)) {
      const hits = r.report.failures.filter((h) => h.state === name), rules = [...new Set(hits.map((h) => h.rule))].sort();
      const widths = [...new Set(hits.flatMap((h) => h.widths))];
      const ok = String(rules) === String([...f.fails].sort()) && (!f.at || f.at(widths)) && (!f.diagnostic || r.manifest.diagnostics.some((d) => d.startsWith(slug(name))));
      expect(`broken: ${name} fails ${f.fails}`, ok, hits.map((h) => `${h.rule} ${h.widths} ${h.detail}`).slice(0, 5).join('\n     ') || (r.complete ? 'nothing failed' : r.output.slice(0, 400)));
    }
    expect('broken pages exit 1', String(r.exits) === '1,1', `exits ${r.exits} ${JSON.stringify(r.report.errors)}`);
  },
  runs: async () => {
    const plain = source('plain');
    const invalid = async (label, text, wanted, options) => { const r = await run(label, text, options); expect(`${label} exits 2`, r.exit === 2 && wanted.test(r.output), `exit ${r.exit}: ${r.output.slice(0, 300)}`); };
    await Promise.all([
      invalid('empty states', config([]), /at least one state/),
      invalid('dirty tree', config([plain]), /uncommitted or untracked files.*new\.txt/, { before: (dir) => writeFileSync(path.join(dir, 'new.txt'), 'x') }),
      invalid('missing dependencies', config([plain]).replace(JSON.stringify(DEPS), "'./nowhere'"), /cannot find playwright in .*nowhere[^]*npm i -D/),
      invalid('output directory with other files', config([plain]), /not written by ui-gate/, { before: (dir) => { mkdirSync(path.join(dir, 'out')); writeFileSync(path.join(dir, 'out', 'keep.txt'), 'x'); } }),
      invalid('unmocked API call', config([source('late data in reserved space').replace(/routes: \{.*?\} \} \}/, 'routes: {}')]), /no fixture for GET .*\/api\/total/),
      invalid('unmocked fetch outside the api glob', config([stateSource('pageData', pageData)]), /no fixture for GET .*\/page-data\.json/),
      invalid('unmocked call in a pending state', config([stateSource('pendingLeak', pendingLeak)]), /no fixture for GET .*\/api\/profile/),
      invalid('unmocked call made by act in a pending state', config([stateSource('pendingRefresh', pendingRefresh)]), /no fixture for GET .*\/api\/refresh/),
      invalid('fixture that throws', config([source('late data in reserved space').replace(/routes: \{.*?\} \} \}/, "routes: { '**/api/total': () => { throw new Error('bad fixture'); } }")]), /fixture .*bad fixture/),
      invalid('nothing for judges to see', config([plain.replace('primary', 'stress: true, primary').replace('routes', 'stress: true, routes')]), /at least one state without stress/),
    ]);
    const waiver = "waivers: [{ rule: 'image', selector: 'img', state: 'broken image', reason: 'the CDN is off in fixtures' }, { rule: 'cls', state: 'plain', reason: 'never needed' }],";
    const options = `allowUnmockedApi: false, captureWidths: [768], themes: ['light', 'dark'], contextOptions: { extraHTTPHeaders: { 'x-fixture': 'yes' } }, setup: async ({ page, state }) => { await page.addInitScript((s) => { window.fromSetup = s; }, state); },`;
    const [waived, dirty, stress, custom, allowed, odd, unset] = await Promise.all([
      run('waiver', config([source('broken image'), plain], waiver)),
      run('allow dirty', config([plain]), { args: ['--allow-dirty'], before: (dir) => writeFileSync(path.join(dir, 'new.txt'), 'x') }),
      run('stress state', config([plain, source('radio group').replace('primary', 'stress: true, primary').replace('routes', 'stress: true, routes')])),
      run('optional settings', config([stateSource('configured', configured)], options)),
      run('allowed request', config([stateSource('pageData', pageData)], "allowUnmockedApi: ['**/page-data.json'],")),
      run('unreadable breakpoint', config([stateSource('oddQuery', oddQuery)])),
      run('unset target sizes', config([source('small buttons on touch'), source('crowded small buttons on desktop')], 'minTarget: { mobile: undefined, desktop: null },')),
    ]);
    expect('target sizes left undefined or null keep their defaults', new Set(unset.report?.failures.filter((f) => f.rule === 'target').map((f) => f.state)).size === 2, unset.output);
    expect('allowUnmockedApi lets the listed request through', allowed.exit === 0, allowed.output);
    expect('a breakpoint the gate cannot work out is reported', odd.exit === 0 && odd.report.warnings.some((w) => w.includes('10vw')), odd.output);
    expect('the packet carries checksums that match its PNGs', stress.sums === stress.packet.files.map((f) => `${f.sha256}  ${f.file}\n`).join(''), stress.output);
    expect('themes, captureWidths, contextOptions and setup take effect', custom.exit === 0 && ['light-768x900', 'dark-390x844', 'dark-1440x900'].every((k) => custom.manifest.files.some((f) => f.file.includes(k))), custom.output);
    expect('breakpoints only the dark theme loads are found', [904, 905, 906].every((w) => custom.manifest?.widths.includes(w)), String(custom.manifest?.widths));
    expect('a waiver is reported word for word and passes', waived.exit === 0 && waived.report.waived[0]?.reason === 'the CDN is off in fixtures' && waived.report.waivers.length === 2, waived.output);
    expect('an unused waiver is flagged', waived.report?.warnings.some((w) => w.includes('matched nothing')));
    expect('--allow-dirty runs and marks the manifest', dirty.exit === 0 && dirty.manifest.dirty === true, dirty.output);
    expect('stress states stay out of the judge packet', stress.exit === 0 && stress.manifest.files.length > stress.packet.files.length && stress.packet.files.every((f) => f.state === 'plain'), stress.output);
  },
};

const chosen = process.argv.slice(2).length ? process.argv.slice(2) : Object.keys(suites);
try { await Promise.all(chosen.map((name) => suites[name]())); } finally { server.close(); rmSync(work, { recursive: true, force: true }); }
console.log(failed ? `${failed} failed` : 'all passed');
process.exitCode = failed ? 1 : 0;
